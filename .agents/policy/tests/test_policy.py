"""Tests for the runtime-neutral command policy (.agents/policy/policy.py).

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import collections
import dataclasses
import importlib.util
import inspect
import json
import os
import random
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402
# Every evaluation here judges the template's rules, never a project's own file (#1314).
from policy_isolation import setUpModule  # noqa: E402,F401
from tiers import slow  # noqa: E402


def action(command, config=None):
    return policy.evaluate(command, config or {}).action


# The deny reasons of the launch and git-directory rules, spelled here and never read from
# the policy, so a reason that changes there fails a test here (#1321).
LAUNCH_START_REASON = ("A launched role cannot start another role through "
                       "scripts/agent_launch.py (template ADR 0063).")
# The unread python write names a stated form, the file tools, so its reason ends with the
# stated-form note; a line with another objection gets it without the note (#1229).
PYTHON_UNREAD_WRITE_OBJECTION = (
    "This python heredoc writes a file at a path the policy cannot read from the line (a "
    "path the program computes). The form to use instead: make every file change with the "
    "Edit and Write tools, and run a script only to read files and run tests, never to "
    "write a file (template ADR 0063, template ADR 0068).")
PYTHON_UNREAD_WRITE_REASON = (
    PYTHON_UNREAD_WRITE_OBJECTION + " Stated form: run the command once in the form this "
    "message names; a second deny stops the unit (agent-delivery Section 2).")
_GIT_PROGRAM_WRITE_REASON = (
    "This line may write {}, whose content may then run as a program; change ordinary files "
    "with the Edit and Write tools, not the shell, and leave hooks and git settings to the "
    "maintainer (template ADR 0063, template ADR 0068).")
GIT_PROGRAM_WRITE_REASONS = {
    "init": _GIT_PROGRAM_WRITE_REASON.format(
        "into the git directory through a git init that copies a template directory"),
    "hook": _GIT_PROGRAM_WRITE_REASON.format(
        "a git hook or a configuration file that git or gh reads (a file written, copied, "
        "moved or linked into the git directory or onto such a file, or the core.hooksPath "
        "setting)"),
}
_GIT_DIR_WRITE_REASON = (
    "This line may write into the git directory through {}; change ordinary files with the "
    "Edit and Write tools, not the shell (template ADR 0063).")
GIT_DIR_WRITE_REASONS = {
    "destination": _GIT_DIR_WRITE_REASON.format("a redirection or a program's destination"),
    "link": _GIT_DIR_WRITE_REASON.format(
        "a link or bind of a source that may be the git directory"),
    "code": _GIT_DIR_WRITE_REASON.format("inline code on a line that names the git directory"),
    "script": _GIT_DIR_WRITE_REASON.format(
        "a script the line writes or a variable names, or one given a path there"),
}
# Every reason one of those rules gives a subagent outside the read-only allowlist.
LAUNCH_RULE_REASONS = frozenset(
    [LAUNCH_START_REASON, PYTHON_UNREAD_WRITE_REASON, PYTHON_UNREAD_WRITE_OBJECTION]
    + list(GIT_PROGRAM_WRITE_REASONS.values()) + list(GIT_DIR_WRITE_REASONS.values()))


# One letter per pinned reason, for a list of lines whose reasons differ: `L` the launch
# start, `p` the unread python write with its stated-form note and `o` the same write
# beside another objection, without the note, `i` and `h` the writes git may run, and `d`,
# `l`, `c` and `s` the other git-directory writes.
REASON_CODES = {
    "L": LAUNCH_START_REASON, "p": PYTHON_UNREAD_WRITE_REASON,
    "o": PYTHON_UNREAD_WRITE_OBJECTION,
    "i": GIT_PROGRAM_WRITE_REASONS["init"], "h": GIT_PROGRAM_WRITE_REASONS["hook"],
    "d": GIT_DIR_WRITE_REASONS["destination"], "l": GIT_DIR_WRITE_REASONS["link"],
    "c": GIT_DIR_WRITE_REASONS["code"], "s": GIT_DIR_WRITE_REASONS["script"],
}


def pinned_reasons(commands, codes):
    """Each of `commands` with the reason pinned for it: `codes` holds one letter of
    `REASON_CODES` per command, in their order, and spaces that only group them."""
    codes = "".join(codes.split())
    if len(codes) != len(commands):
        raise AssertionError("{} reason codes for {} commands".format(len(codes), len(commands)))
    return [(command, REASON_CODES[code]) for command, code in zip(commands, codes)]


# What a code deny adds after its kind (#1629): the word that made the line name the git
# directory, and the stated form or why none exists. The pins above judge the kind;
# `GitDirReadOnlyCodeTest` pins the additions. Only a whole code reason with both additions
# matches, so the reason of every other kind, and any other text, compares in full.
_CODE_REASON_HEAD, _CODE_REASON_TAIL = GIT_DIR_WRITE_REASONS["code"].split(";", 1)
_CODE_REASON_ADDITIONS = re.compile(
    re.escape(_CODE_REASON_HEAD) + r" \(the word `[^`]*`[^)]*\)"
    + re.escape(";" + _CODE_REASON_TAIL)
    + r" (?:The form to use instead: |No form exists for it: ).+",
    re.DOTALL)


# What a destination deny adds after its kind (#1860, AC5): the word the policy could not
# read, as a destination or as a `cd` target. Only that exact addition matches.
_DESTINATION_REASON_HEAD, _DESTINATION_REASON_TAIL = (
    GIT_DIR_WRITE_REASONS["destination"].split(";", 1))
_DESTINATION_REASON_WORD = re.compile(
    re.escape(_DESTINATION_REASON_HEAD)
    + r" \(the word `[^`]*`, a (?:destination|`cd` target) the policy cannot read\)"
    + re.escape(";" + _DESTINATION_REASON_TAIL))


def unread_destination_reason(word, what="destination"):
    """The destination reason that names `word`, which the policy could not read, as
    `what`: "destination" or "`cd` target" (#1860, AC5)."""
    return "{} (the word `{}`, a {} the policy cannot read);{}".format(
        _DESTINATION_REASON_HEAD, word, what, _DESTINATION_REASON_TAIL)


# What a launch-start deny adds when none of the line's commands was read as a start
# (#1861, AC5): the code the rule could not read. Only one of these exact additions matches.
LAUNCH_UNREAD_STARTUP = "a startup file that a shell or python reads on this line"
LAUNCH_UNREAD_HEREDOC = ("a python heredoc that hides the launcher's path or writes to a "
                         "path it computes")
LAUNCH_UNREAD_PROGRAM = "a program word the shell computes"
_LAUNCH_UNREAD_ADDITION = (" No command of this line was read as a start: the rule could "
                           "not read {}, which may run the launcher.")
_LAUNCH_REASON_UNREAD = re.compile(
    re.escape(LAUNCH_START_REASON) + re.escape(_LAUNCH_UNREAD_ADDITION).replace(
        re.escape("{}"), "(?:the code `[^`]*` runs|{})".format("|".join(map(re.escape, (
            LAUNCH_UNREAD_STARTUP, LAUNCH_UNREAD_HEREDOC, LAUNCH_UNREAD_PROGRAM))))))


def launch_unread_reason(what):
    """The launch-start reason for a line denied for code the rule could not read, which
    it names as `what` (#1861, AC5)."""
    return LAUNCH_START_REASON + _LAUNCH_UNREAD_ADDITION.format(what)


def kind_reason(reason):
    """A deny reason without what a code deny adds after its kind, the unread word a
    destination deny adds, or the unread code a launch-start deny names, for the pins
    above."""
    if reason and _CODE_REASON_ADDITIONS.fullmatch(reason):
        return GIT_DIR_WRITE_REASONS["code"]
    if reason and _DESTINATION_REASON_WORD.fullmatch(reason):
        return GIT_DIR_WRITE_REASONS["destination"]
    if reason and _LAUNCH_REASON_UNREAD.fullmatch(reason):
        return LAUNCH_START_REASON
    return reason


class KindReasonTest(unittest.TestCase):
    """`kind_reason` drops only what a code deny adds, so the pins of the other kinds still
    compare the full reason (#1629)."""

    def test_a_code_reason_with_its_additions_compares_equal_to_its_kind(self):
        code = GIT_DIR_WRITE_REASONS["code"]
        head, tail = code.split(";", 1)
        for after in (" The form to use instead: the same inline python. Stated form: run it.",
                      " No form exists for it: code that builds the name hides the path."):
            with self.subTest(after=after):
                reason = head + " (the word `.git/`);" + tail + after
                self.assertEqual(kind_reason(reason), code)

    def test_a_destination_reason_with_its_unread_word_compares_equal_to_its_kind(self):
        destination = GIT_DIR_WRITE_REASONS["destination"]
        for word, what in (("$D", "`cd` target"), ("/tmp/$(...).md", "destination")):
            with self.subTest(word=word):
                reason = unread_destination_reason(word, what)
                self.assertNotEqual(reason, destination)
                self.assertEqual(kind_reason(reason), destination)
                self.assertNotEqual(kind_reason(reason + " More."), destination)

    def test_text_added_to_another_kind_is_kept(self):
        note = (" Stated form: run the command once in the form this message names; a "
                "second deny stops the unit (agent-delivery Section 2).")
        for kind in ("destination", "link", "script"):
            reason = GIT_DIR_WRITE_REASONS[kind]
            head, tail = reason.split(";", 1)
            for changed in (reason + note,
                            reason + " The form to use instead: anything.",
                            head + " (the word `.git/`);" + tail):
                with self.subTest(kind=kind, changed=changed):
                    self.assertNotEqual(kind_reason(changed), reason)

    def test_other_text_after_a_code_reason_is_kept(self):
        code = GIT_DIR_WRITE_REASONS["code"]
        self.assertNotEqual(kind_reason(code + " Stated form: run it again."), code)


class NeutralCommandsTest(unittest.TestCase):
    """Commands the shared policy has no opinion on are left to the runtime."""

    def test_routine_commands_are_allowed(self):
        for cmd in [
            "git status --short",
            "git ls-files",
            "git add README.md",
            "git merge --abort",
            "git tag",
            "git tag -l 'v*'",
            "gh pr create --base main --title 'x'",
            "gh pr view 3",
            "docker compose ps",
            "docker compose logs -f api",
            "make test",
            "pytest -k 'not ls'",
            "",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")

    def test_quoted_text_is_not_mistaken_for_a_command(self):
        for cmd in [
            'git commit -m "docs: never run git add ."',
            "git commit -m 'chore: avoid docker compose down in CI'",
            "echo 'gh pr merge is gated'",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")

    def test_heredoc_bodies_are_not_commands(self):
        cmd = "cat <<'EOF' > notes.md\ndocker compose down\ngit add .\nEOF"
        self.assertEqual(action(cmd), "allow")


class DenyTest(unittest.TestCase):
    def test_destructive_infrastructure_is_denied(self):
        for cmd in [
            "docker compose down",
            "docker-compose up -d",
            "docker compose restart api",
            "docker stop web",
            "/usr/bin/docker rm -f web",
            "docker system prune -af",
            "make up",
            "make build",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")

    def test_compose_global_options_do_not_hide_the_subcommand(self):
        # `docker compose -f x.yml down` is as destructive as `docker compose down`.
        for cmd in ["docker compose -f x.yml down", "docker compose -p proj --profile gpu up -d",
                    "docker compose --project-directory ./app restart web",
                    "docker-compose -f a.yml -f b.yml rm -f", "docker compose --verbose down",
                    "docker compose --file=x.yml stop api"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")
        for cmd in ["docker compose -f x.yml ps", "docker compose -f x.yml logs -f api",
                    "docker compose --profile gpu config", "docker compose -f down.yml ps"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")

    COMPOSE_SERVICE_FORMS = [
        "docker compose watch", "docker compose watch api", "docker-compose watch",
        "docker compose run web sh", "docker compose run --rm web sh",
        "docker compose run -d web", "docker-compose run web",
    ]
    SWARM_FORMS = [
        "docker service update --force web", "docker service update --image x:2 web",
        "docker service scale web=3", "docker service rm web", "docker service remove web",
        "docker service create --name web nginx", "docker service rollback web",
        "docker stack deploy -c stack.yml s", "docker stack rm s", "docker stack remove s",
        "docker stack up -c stack.yml s",
    ]

    def test_compose_watch_and_run_with_dependencies_are_denied(self):
        # `watch` rebuilds and recreates a service; `run` without `--no-deps` starts the
        # stopped services it depends on (#625).
        for cmd in self.COMPOSE_SERVICE_FORMS:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")

    def test_compose_run_without_dependencies_and_read_forms_stay_allowed(self):
        for cmd in ["docker compose run --no-deps web sh", "docker compose run --rm --no-deps web",
                    "docker-compose run --no-deps web", "docker compose ps", "docker compose logs web",
                    "docker compose config", "docker compose images", "docker exec web ls",
                    "docker cp web:/a /tmp/a", "docker service ls", "docker service ps web",
                    "docker service logs web", "docker service inspect web", "docker stack ls",
                    "docker stack ps s", "docker stack services s"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")

    RUN_DENIED = [
        "docker compose run web cmd --no-deps", "docker compose run -e --no-deps web cmd",
        "docker compose run --env --no-deps web cmd", "docker compose run $OPTS web",
        "docker compose run -e $A --no-deps web", "docker compose run -- --no-deps web",
        "docker compose run --rm web --no-deps", "docker compose run --unknown --no-deps web",
        "docker compose run --no-deps=false web", "docker compose run --no-deps=true web",
        "docker compose run -it web sh", "docker compose run -i -e --no-deps web",
    ]
    RUN_ALLOWED = [
        "docker compose run --no-deps web cmd", "docker compose run -e A=1 --no-deps web cmd",
        "docker compose run --rm --no-deps web", "docker compose run --env=A=1 --no-deps web",
        "docker compose run -e 'A=1 2' --no-deps web", "docker compose run -ieA=1 --no-deps web",
        "docker compose run -v /a:/b -w /c -u 1000 --no-deps web cmd --no-deps",
        "docker compose run --entrypoint sh --pull never --no-deps web",
        "docker compose run --rm -it --no-deps web sh", "docker compose run -dT --no-deps web",
        "docker compose run --tty --no-tty --no-deps web",
    ]

    def test_compose_run_no_deps_counts_only_among_runs_own_options(self):
        # A `--no-deps` after the service name, or the value of an option, is not run's flag.
        for form in self.RUN_DENIED:
            for cmd in (form, f"sudo {form}", f"env FOO=1 {form}",
                        form.replace("docker compose ", "docker compose -f f -p p ", 1)):
                with self.subTest(cmd=cmd):
                    self.assertEqual(action(cmd), "deny")
        for form in self.RUN_ALLOWED:
            for cmd in (form, f"sudo {form}", f"env FOO=1 {form}",
                        form.replace("docker compose ", "docker compose -f f -p p ", 1)):
                with self.subTest(cmd=cmd):
                    self.assertEqual(action(cmd), "allow")

    def test_swarm_service_and_stack_changes_are_denied(self):
        for cmd in self.SWARM_FORMS:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")

    def test_the_new_forms_are_denied_behind_wrappers_and_global_options(self):
        forms = self.COMPOSE_SERVICE_FORMS[:5] + self.SWARM_FORMS[:5] + self.SWARM_FORMS[7:9]
        for form in forms:
            for cmd in (f"sudo {form}", f"env FOO=1 {form}", f"echo web | xargs {form}",
                        form.replace("docker ", "docker -H tcp://h:2375 ", 1),
                        form.replace("docker compose ", "docker compose -f f.yml -p p ", 1)):
                with self.subTest(cmd=cmd):
                    self.assertEqual(action(cmd), "deny")
        self.assertEqual(action("docker -H x compose -f f -p p watch"), "deny")
        self.assertEqual(action("sudo docker compose -f f -p p run --no-deps web"), "allow")
        self.assertEqual(action("docker -H x compose run --no-deps web"), "allow")

    def test_directory_level_staging_is_denied(self):
        for cmd in ["git add .", "git add -A", "git add --all", "git add src/"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")

    def test_staging_a_directory_by_name_is_denied(self):
        # The text rule only sees `.`, `-A`, or a trailing `/`; the adapter-supplied predicate
        # catches a directory named without one.
        directories = {"src", "docs", "a dir", ".claude/skills"}
        is_directory = lambda path: os.path.normpath(path) in directories  # noqa: E731
        cases = {
            "git add src": "deny",
            "git add README.md docs": "deny",
            "git add -- docs": "deny",
            "echo ok && git add docs": "deny",
            "git add 'a dir'": "deny",
            "git add src/a.py": "allow",
            "git add -p src/a.py": "allow",
            # The generated skill mirror is the one allowed directory add (AGENTS.md §8).
            "git add .claude/skills": "allow",
            "git add ./.claude/skills": "allow",
            'git commit -m "then git add docs"': "allow",
        }
        for cmd, expected in cases.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(
                    policy.evaluate(cmd, {}, is_directory=is_directory).action, expected)

    def test_without_a_directory_predicate_only_the_text_rule_applies(self):
        self.assertEqual(action("git add src"), "allow")
        self.assertEqual(action("git add src/"), "deny")

    def test_local_merge_is_denied(self):
        self.assertEqual(action("git merge dev"), "deny")

    def test_fast_forward_onto_the_own_upstream_is_allowed(self):
        """`git merge --ff-only` onto the current branch's own upstream creates no merge and
        syncs a local branch; every other merge stays denied (#585)."""
        for cmd in ["git merge --ff-only", "git merge --ff-only @{u}",
                    "git merge --ff-only @{upstream}", "git merge --ff-only -q @{u}",
                    "git -C ../main merge --ff-only @{u}", "git fetch && git merge --ff-only @{u}",
                    "git -C '/a b' merge --ff-only", "git merge --ff-only --quiet"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")
        for cmd in ["git merge --ff-only dev", "git merge --ff-only origin/dev",
                    "git merge --ff-only main@{u}", "git merge --ff-only @{push}",
                    "git merge --ff-only @{u} dev", "git merge @{u}", "git merge --ff @{u}",
                    "git merge --ff-only --no-ff @{u}", "git merge --ff-only -s ours @{u}",
                    "git merge --ff-only -- @{u}", "git merge --ff-only --squash @{u}",
                    "git merge --ff-only -m x @{u}", "git merge --ff-only @{U}",
                    "git merge --ff-only @{u}; git merge dev"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")
        # Inline config or environment can redefine the upstream for that one run.
        for cmd in ["git -c branch.main.remote=. -c branch.main.merge=refs/heads/feat "
                    "merge --ff-only",
                    "git -c branch.main.merge=refs/heads/feat merge --ff-only @{u}",
                    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=branch.main.merge "
                    "GIT_CONFIG_VALUE_0=refs/heads/feat git merge --ff-only",
                    "git -c merge.defaultToUpstream=false merge --ff-only",
                    "git --config-env=branch.main.merge=FEAT merge --ff-only",
                    "env GIT_CONFIG_PARAMETERS=x git merge --ff-only @{u}",
                    "env git merge --ff-only", "GIT_DIR=/x/.git git merge --ff-only",
                    "git --git-dir=/x/.git merge --ff-only", "git --work-tree=/x merge --ff-only",
                    "git --namespace=x merge --ff-only", "git --exec-path=/x merge --ff-only",
                    "git -C ../main -c branch.main.merge=refs/heads/feat merge --ff-only"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")
        # Only a bare `git [-C <literal dir>] merge --ff-only [-q|--quiet] [@{u}|@{upstream}]`
        # is exempt: a runner or wrapper can append arguments or change the environment, and an
        # expansion, glob, or brace can split into more words, such as `-c` or a branch.
        for cmd in ["echo dev | xargs git merge --ff-only", "xargs -a f git merge --ff-only",
                    "git -C $X merge --ff-only", "git $X merge --ff-only",
                    "sudo -E git merge --ff-only", "sudo -u root git merge --ff-only",
                    "command git merge --ff-only", "nice git merge --ff-only",
                    'git -C "$D" merge --ff-only', "git -C a* merge --ff-only",
                    "git -C {a,b} merge --ff-only", "git merge @{u} --ff-only",
                    "git merge --quiet --ff-only", "git merge -q --ff-only",
                    "git merge --ff-only @{u} -q", "/usr/bin/git merge --ff-only",
                    "\\git merge --ff-only", "git ${X}merge --ff-only",
                    "git merge --ff-only '@{u}x'", "git -C . -C .. merge --ff-only",
                    "git merge --ff-only > out", "true && git -C $X merge --ff-only"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")

    def test_wrapped_and_compound_forms_are_detected(self):
        for cmd in [
            "cd app && docker compose down",
            "git status; docker compose down",
            "true || docker kill web",
            'bash -c "docker compose down"',
            "sh -lc 'docker compose down'",
            "sudo docker rm web",
            "FOO=1 docker system prune -af",
            "env FOO=1 docker stop web",
            "echo $(docker compose down)",
            'echo "$(docker compose down)"',
            "echo `docker kill web`",
            "(docker compose down)",
            "cat <<EOF\nx\nEOF\ndocker compose down",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")

    def test_unparseable_command_falls_back_to_raw_matching(self):
        self.assertEqual(action('docker compose down "'), "deny")

    def test_deny_reason_is_reported(self):
        decision = policy.evaluate("docker compose down", {})
        self.assertIn("docker compose", decision.reason)


class MakeTargetsTest(unittest.TestCase):
    """The make-infrastructure rule judges every target of a make command, wherever it sits
    after make's options and their values (#1084)."""

    ROLES = (None, "implementer", "integrator", "reviewer")

    # A denied target after an option, an option's value, or another target.
    HIDDEN = [
        "make -j4 down", "make -k down", "make -C . down", "make build down",
        "make test down", "make -j 4 down", "make --no-print-directory down",
        "make -C sub -f x.mk up", "make --directory=sub restart", "make -Csub build",
        "make -sC sub down", "make V=1 down", "make -- down", "make lint -k up-api",
        "sudo make -j4 down", "env A=1 make -k down", "bash -c 'make -j4 down'",
        "cd app && make -C . down",
    ]

    def test_a_denied_target_after_options_is_judged_as_make_down(self):
        for role in self.ROLES:
            expected = policy.evaluate("make down", {}, agent=role)
            self.assertEqual(expected.action, "deny")
            for cmd in self.HIDDEN:
                with self.subTest(role=role, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role), expected)

    # Other targets after options, and option values or assignments that only name a denied
    # target: a directory, a makefile, an old or new file, an included directory, an evaluated
    # string, or a variable's value.
    KEPT = [
        "make -j4 test", "make -C sub lint", "make -k test", "make -j 4 lint",
        "make -C build test", "make -Cdown lint", "make --directory build test",
        "make --directory=down lint", "make -f down.mk test", "make -f down test",
        "make --file up lint", "make --makefile=up test", "make -o build test",
        "make --old-file restart lint", "make -W up test", "make --what-if down lint",
        "make -I build test", "make --include-dir down lint", "make -E down test",
        "make --eval up lint", "make -kC down test", "make -sf up lint",
        "make test ARGS=down", "make lint V=build", "make -j4 test lint",
    ]

    def test_other_targets_after_options_keep_their_decision(self):
        for role in self.ROLES:
            expected = policy.evaluate("make test", {}, agent=role).action
            self.assertEqual(expected, "deny" if role == "reviewer" else "allow")
            for cmd in self.KEPT:
                with self.subTest(role=role, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, expected)

    # `gmake` is GNU make under the name some systems install it as (#1207): judged as make,
    # through the wrappers and privilege runners the make rule already reads.
    GMAKE_DENIED = [
        "gmake down", "gmake -j4 down", "gmake up", "gmake build", "gmake restart",
        "gmake -C sub -f x.mk up", "gmake test down", "gmake V=1 down", "/usr/bin/gmake down",
        "sudo gmake -j4 down", "env A=1 gmake -k down", "bash -c 'gmake -j4 down'",
        "cd app && gmake -C . down",
    ]
    GMAKE_KEPT = ["gmake test", "gmake -j4 test", "gmake -C down test", "gmake test ARGS=up"]

    def test_gmake_is_judged_as_make(self):
        for role in self.ROLES:
            expected = policy.evaluate("make down", {}, agent=role)
            kept = policy.evaluate("make test", {}, agent=role).action
            for cmd in self.GMAKE_DENIED:
                with self.subTest(role=role, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role), expected)
            for cmd in self.GMAKE_KEPT:
                with self.subTest(role=role, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, kept)

    # GNU make reads a long option's unambiguous abbreviation as the option (getopt_long), so
    # the word after an abbreviated value-taking option is its value, not a target (#1207).
    ABBREVIATED_KEPT = [
        "make --dir build test", "make --di down lint", "make --dir=down lint",
        "make --fi up test", "make --f down lint", "make --makef up test",
        "make --in down lint", "make --ol restart lint", "make --assume-o build test",
        "make --wh down lint", "make --new up test", "make --assume-n down lint",
        "make --ev up lint", "gmake --dir build test",
    ]
    # An ambiguous prefix makes GNU make fail without running; the policy fails closed and
    # reads it as taking no value, so the word after it is judged as a target. So is an
    # abbreviation of an option that takes no value, or of none.
    ABBREVIATED_DENIED = [
        "make --d down test", "make --e down test", "make --i down test",
        "make --o down test", "make --w down lint", "make --ma up test",
        "make --assume down test", "make --j down test", "make --no-print down",
        "make --directory-x down", "gmake --d down test",
    ]

    def test_a_construct_after_make_or_gmake_leaves_the_line_unreadable(self):
        # The shared guard reads the programs the make rule names (#1058, #1207).
        for program in ("make", "gmake"):
            for role in ("implementer", "integrator"):
                with self.subTest(role=role, program=program):
                    decision = policy.evaluate(f"{program} test | grep +(a|b)", {}, agent=role)
                    self.assertEqual(decision.action, "deny", decision.reason)

    def test_an_abbreviated_long_option_is_read_as_gnu_make_reads_it(self):
        for role in self.ROLES:
            denied = policy.evaluate("make down", {}, agent=role)
            kept = policy.evaluate("make test", {}, agent=role).action
            for cmd in self.ABBREVIATED_KEPT:
                with self.subTest(role=role, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, kept)
            for cmd in self.ABBREVIATED_DENIED:
                with self.subTest(role=role, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role), denied)

    def test_the_skill_and_the_policy_agree_on_the_forbidden_make_targets(self):
        # docker-operations lists the make targets agents never run; the policy denies each
        # of them, `make clean` included, which prunes containers and build cache (#1207).
        skill = (Path(__file__).resolve().parents[2] / "skills" / "docker-operations"
                 / "SKILL.md").read_text()
        row = next(line for line in skill.splitlines()
                   if line.startswith("| `make up`") and "FORBIDDEN" in line)
        commands = re.findall(r"`(make [a-z]+)`", row)
        self.assertIn("make clean", commands)
        for role in self.ROLES:
            expected = policy.evaluate("make down", {}, agent=role)
            for cmd in commands + ["make -k clean", "make test clean", "gmake clean"]:
                with self.subTest(role=role, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role), expected)


class RunTimeWordsTest(unittest.TestCase):
    """A git command whose runner adds words at run time (`xargs` appends its input, or puts
    it where its replacement string stands; `find -exec` and `parallel` fill in `{}`) is
    judged as if those words could be any word: a gate that some word would trip takes its
    action (#597)."""

    def test_merge_run_through_xargs_is_denied(self):
        for cmd in ["echo dev | xargs git merge", "xargs -a f git merge",
                    "echo dev | xargs -I{} git merge {}", "echo dev | xargs -I % git merge %",
                    "echo dev | xargs -i git merge {}", "echo dev | xargs --replace=B git merge B",
                    "git merge --ff-only @{u} | xargs git merge", "echo dev | xargs -0 git merge",
                    "echo dev | xargs -n1 git merge", "echo dev | xargs -r git merge",
                    "echo dev | xargs -n1 -P2 -r git merge", "echo dev | xargs -- git merge",
                    "echo dev | xargs -0rn1 git merge", "echo dev | xargs git -C . merge",
                    "echo dev | xargs sudo git merge", "echo dev | sudo xargs git merge",
                    "echo dev | timeout 5 xargs git merge", "echo dev | xargs env git merge",
                    "echo dev | /usr/bin/xargs git merge", "echo dev | xargs xargs git merge",
                    "echo dev | parallel git merge", "echo dev | parallel -j2 git merge"]:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {})
                self.assertEqual(decision.action, "deny")
                self.assertIn("Local merges", decision.reason)

    def test_other_gates_take_their_action(self):
        cases = {
            "echo src | xargs git add": "deny",
            "git diff --name-only | xargs git add": "deny",
            "echo v1 | xargs git tag": "ask",
            "echo v1 | xargs git tag -a -m x": "ask",
            "echo v1 | xargs -I% git tag %": "ask",
            "echo 1 | xargs -I N git push origin vN": "ask",
            "echo main | xargs -I B git push origin HEAD:refs/heads/B": "deny",
            "find . -name x -exec git tag {} ;": "ask",
            # A pushed word could name a bot's branch.
            "echo x | xargs git send-pack": "deny",
            "echo x | xargs git push origin": "deny",
            "echo x | xargs git push -u origin": "deny",
            "echo main | xargs -I% git push origin %": "deny",
            "echo main | xargs -I % git push origin refs/heads/%": "deny",
            "echo main | xargs -i git push origin {}": "deny",
            "find . -exec git push origin {} ;": "deny",
            "find . -exec git push origin {} +": "deny",
        }
        for cmd, expected in cases.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), expected)

    def test_a_push_without_bot_prefixes_asks(self):
        config = {"bot_branch_prefixes": []}
        for cmd in ["echo x | xargs git push origin", "echo x | xargs -I% git push origin %"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd, config), "ask")

    def test_configured_bot_prefixes_are_among_the_words(self):
        config = {"bot_branch_prefixes": ["snyk/"]}
        decision = policy.evaluate("echo x | xargs git push origin feat/a", config)
        self.assertEqual(decision.action, "deny")
        self.assertIn("snyk/", decision.reason)

    def test_reads_and_commands_no_word_gates_stay_allowed(self):
        for cmd in ["echo x | xargs git log", "echo x | xargs git status",
                    "echo f | xargs git diff", "echo x | xargs git show",
                    "echo x | xargs git tag -l", "echo x | xargs git merge --abort",
                    "git log | xargs echo", "echo f | xargs -I{} git log {}",
                    "find . -name '*.py' -exec git log {} ;", "echo f | xargs git rm --cached",
                    "parallel git log ::: a b"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")

    def test_runners_after_xargs_still_get_its_words(self):
        # The words xargs appends reach the git command through any runner it starts, and
        # through a chain of them (#597, review of #627).
        inner = {
            "watch git merge": "deny", "watch -x git merge": "deny",
            "runuser -u u git merge": "deny", "flock -x /tmp/l git merge": "deny",
            "watch git add": "deny", "flock -x /tmp/l git add": "deny",
            "runuser -u u git tag": "ask", "watch git push origin": "deny",
            "nice timeout 5 git merge": "deny", "flock /l watch -x git merge": "deny",
            "watch -x flock /l runuser -u u git add": "deny",
        }
        for command, expected in inner.items():
            for outer in ["xargs", "sudo xargs", "xargs sudo", "env xargs", "xargs env",
                          "nice xargs", "xargs nice", "xargs -0 -n1"]:
                cmd = f"echo x | {outer} {command}"
                with self.subTest(cmd=cmd):
                    self.assertEqual(action(cmd), expected)

    def test_runners_after_a_replacing_runner_still_get_its_words(self):
        for cmd in ["echo dev | xargs -I B watch -x git merge B",
                    "echo dev | xargs -I B flock /l git merge B",
                    "echo dev | xargs -i runuser -u u git merge {}",
                    "find . -exec watch -x git merge {} ;",
                    "find . -exec flock /l git merge {} ;",
                    "echo dev | parallel watch -x git merge"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")

    def test_runners_without_run_time_words_keep_their_decision(self):
        for cmd in ["watch -x git merge --abort", "flock /l git log", "echo x | xargs watch ls",
                    "echo x | xargs flock /l git status", "runuser -u u git merge --abort"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")

    def test_braces_typed_directly_are_a_word(self):
        # `{}` stands for a run-time word only where a runner fills it in.
        config = {"bot_branch_prefixes": []}
        for cmd in ["git push origin {}", "git tag -l {}", "flock /l git push origin {}",
                    "git merge-base {} HEAD"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd, config), "allow")
        self.assertEqual(action("find . -exec git push origin {} ;", config), "ask")

    def test_upstream_fast_forward_run_directly_is_still_allowed(self):
        self.assertEqual(action("git merge --ff-only @{u}"), "allow")
        self.assertEqual(action("git merge --ff-only"), "allow")
        self.assertEqual(action("echo x | xargs git merge --ff-only @{u}"), "deny")


class AskTest(unittest.TestCase):
    """Human-in-the-loop gates: terminal or outward-facing actions."""

    def test_merges_through_the_github_api_ask(self):
        # A PR merged through the API skips both the prompt and scripts/agent_merge.py's gates.
        for cmd in [
            "gh api -X PUT repos/o/r/pulls/12/merge",
            "gh api repos/o/r/pulls/12/merge -X PUT -f merge_method=merge",
            "gh api --method PUT 'repos/{owner}/{repo}/pulls/12/merge'",
            "gh api -XPUT repos/o/r/pulls/12/merge",
            "gh api graphql -f query='mutation { mergePullRequest(input: {pullRequestId: \"x\"}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { enablePullRequestAutoMerge(input: {pullRequestId: \"x\"}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { enqueuePullRequest(input: {pullRequestId: \"x\"}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { mergeBranch(input: {repositoryId: \"x\", base: \"dev\", head: \"y\"}) { clientMutationId } }'",
            "gh api repos/o/r/merges -f base=dev -f head=feat/x",
            "sh -c 'gh api -X PUT repos/o/r/pulls/12/merge'",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "ask")

    def test_ways_around_the_merge_gate_ask(self):
        # Retargeting a PR, moving branch refs, updating a PR branch, or pushing straight to the
        # persistent branches changes what lands where without a reviewed merge.
        for cmd in [
            "gh pr edit 12 --base dev",
            "gh pr edit 12 -B main",
            "gh api -X PATCH repos/o/r/pulls/12 -f base=dev",
            "gh api repos/o/r/pulls/12 -f base=main",
            "gh api -X PUT repos/o/r/pulls/12/update-branch",
            "gh api -X PATCH repos/o/r/git/refs/heads/dev -f sha=abc -F force=true",
            "gh api repos/o/r/git/refs -f ref=refs/heads/x -f sha=abc",
            "gh api -X DELETE repos/o/r/git/refs/heads/feat/sprint-1-x",
            "gh api graphql -f query='mutation { updatePullRequest(input: {pullRequestId: \"x\", baseRefName: \"dev\"}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { updateRefs(input: {repositoryId: \"x\", refUpdates: []}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { createCommitOnBranch(input: {}) { clientMutationId } }'",
            "git push origin dev",
            "git push origin HEAD:main",
            "git push origin +dev",
            "git push origin refs/heads/main",
            # git resolves a destination without refs/ against the remote's refs, so
            # heads/main updates refs/heads/main (#404 review).
            "git push origin HEAD:heads/main",
            "git push origin heads/dev",
            "git push origin +HEAD:heads/main",
            "git push origin --delete heads/dev",
            "git push --all origin",
            "git push --mirror origin",
            "git push origin --delete dev",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "ask")

    def test_a_graphql_query_the_policy_cannot_read_is_denied(self):
        # Without a reader the policy cannot see whether the mutation posts text (#150).
        self.assertEqual(action("gh api graphql -F query=@mutation.graphql"), "deny")

    def test_gh_pr_update_branch_asks_like_the_rest_call(self):
        # Both forms push a head no reviewer has seen, and --rebase rewrites it (#98).
        rest = policy.evaluate("gh api -X PUT repos/o/r/pulls/12/update-branch", {})
        for cmd in [
            "gh pr update-branch 12",
            "gh pr update-branch 12 --rebase",
            "gh pr update-branch",
            "gh -R o/r pr update-branch 12 --rebase",
            "git -C ../wt status && gh pr update-branch 12",
        ]:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {})
                self.assertEqual(decision.action, "ask")
                self.assertEqual(decision.reason, rest.reason)

    def test_everyday_branch_and_pr_work_stays_allowed(self):
        for cmd in [
            "git push -u origin feat/ticket-1.2-advertise",
            "git push origin feat/sprint-1-discovery",
            "git push origin fix/dev-tools-crash",
            "gh pr edit 12 --title 'fix(core): x'",
            "gh pr edit 12 --add-label feat",
            "gh api repos/o/r/pulls/12",
            "gh api repos/o/r/git/refs/heads/dev",
            "gh api repos/o/r/issues/5/sub_issues -F sub_issue_id=1",
            "gh api graphql -f query='query { repository(owner: \"o\", name: \"r\") { id } }'",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")

    def test_ordinary_api_calls_stay_allowed(self):
        for cmd in [
            "gh api repos/o/r/pulls/12",
            "gh api repos/o/r/pulls/12/files",
            "gh api repos/o/r/issues/5/sub_issues -F sub_issue_id=1",
            "gh api graphql -f query='query { viewer { login } }'",
            "gh api repos/o/r/commits/abc/check-runs",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")

    def test_verified_agent_merges_skip_the_prompt_but_raw_merges_ask(self):
        # scripts/agent_merge.py enforces stricter gates than a prompt (template ADR 0007);
        # a raw `gh pr merge` still needs the human.
        for cmd in ["python3 scripts/agent_merge.py 12", "scripts/agent_merge.py 12 --dry-run"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")
        self.assertEqual(action("gh pr merge 12 --merge"), "ask")

    def test_hitl_gates_ask(self):
        for cmd in [
            "gh pr merge 12 --squash",
            "gh release create v2.0.0",
            "git tag v2.0.0",
            "git tag -a v2.0.0 -m 'release'",
            "git push origin --tags",
            "git push origin refs/tags/v2.0.0",
            "gh issue close 4",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "ask")

    def test_deny_takes_precedence_over_ask(self):
        self.assertEqual(action("gh pr merge 1 && docker compose down"), "deny")


class HiddenSubcommandTest(unittest.TestCase):
    """Global options and shell keywords in front of a subcommand must not hide it (#107)."""

    def test_global_options_do_not_hide_a_gate(self):
        cases = {
            "gh -R o/r pr merge 3": "ask",
            "gh --repo o/r pr merge 3": "ask",
            "gh --repo=o/r pr merge 3": "ask",
            "gh -Ro/r pr merge 3": "ask",
            "git -C x push origin dev": "ask",
            "git --no-pager push origin main": "ask",
            "git -c user.name=x -C ../wt push origin dev": "ask",
            "git --git-dir .git --work-tree . push --tags": "ask",
            "git -C x tag v1.0.0": "ask",
            "git -C x merge feat": "deny",
            "git -C /tmp/x add .": "deny",
            "git -P add -A": "deny",
            "docker -H ssh://host stop web": "deny",
            "docker --context prod compose down": "deny",
            "docker -l debug rm -f web": "deny",
        }
        for cmd, expected in cases.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), expected)

    def test_shell_keywords_do_not_hide_a_gate(self):
        cases = {
            "if true; then gh pr merge 3; fi": "ask",
            "if gh pr merge 3; then echo ok; fi": "ask",
            "while true; do git push origin main; done": "ask",
            "for b in x; do git -C $b push origin dev; done": "ask",
            "! git merge feat": "deny",
            "{ git add .; }": "deny",
            "until false; do docker volume prune -f; done": "deny",
        }
        for cmd, expected in cases.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), expected)

    def test_shell_input_is_parsed_as_commands(self):
        # A heredoc or here-string fed to a shell is a script; a substitution in an unquoted
        # heredoc body runs even when the heredoc is data.
        cases = {
            "bash <<EOF\ngit push origin main\nEOF": "ask",
            "sh -s <<'EOF'\ngh pr merge 3\nEOF": "ask",
            "bash <<< 'git merge feat'": "deny",
            "cat <<EOF > notes.md\n$(git push origin dev)\nEOF": "ask",
            "cat <<EOF > notes.md\n`gh pr merge 3`\nEOF": "ask",
            "cat <<'EOF' > notes.md\n$(git push origin dev)\nEOF": "allow",
            "cat <<EOF > notes.md\ngit push origin dev\nEOF": "allow",
        }
        for cmd, expected in cases.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), expected)

    def test_directory_staging_resolves_against_git_dash_c(self):
        directories = {"wt/docs", "docs"}
        is_directory = lambda path: os.path.normpath(path) in directories  # noqa: E731
        cases = {
            "git -C wt add docs": "deny",
            "git -C wt -C . add docs": "deny",
            "git -C wt add a.py": "allow",
            "git -C wt add .claude/skills": "allow",
        }
        for cmd, expected in cases.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(
                    policy.evaluate(cmd, {}, is_directory=is_directory).action, expected)

    def test_global_options_on_routine_commands_stay_allowed(self):
        for cmd in [
            "git -C ../wt status --short",
            "git --no-pager log -1",
            "git -c color.ui=never diff",
            "git -C wt push -u origin feat/ticket-1.2-x",
            "gh -R o/r pr view 3",
            "gh --repo o/r pr create --base dev --title 'fix(core): x'",
            "docker -H ssh://host ps",
            "if [ -f x ]; then echo yes; fi",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")

    def test_every_docker_prune_is_denied(self):
        for cmd in ["docker volume prune -f", "docker image prune -a", "docker container prune",
                    "docker network prune", "docker builder prune -af", "docker buildx prune",
                    "docker system prune"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")
        for cmd in ["docker volume ls", "docker image ls", "echo prune"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")

    def test_every_container_lifecycle_change_is_denied(self):
        # AGENTS.md Section 4: no agent stops, restarts, rebuilds, or removes a shared container
        # on its own (#611); `docker container <verb>` is the same command as `docker <verb>`.
        for verb in ("stop", "kill", "rm", "remove", "restart", "start", "pause", "unpause",
                     "update --restart=always"):
            for cmd in (f"docker {verb} engine", f"docker container {verb} engine",
                        f"sudo docker -H ssh://gpu container {verb} engine"):
                with self.subTest(cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}).action, "deny")
                    self.assertEqual(policy.evaluate(cmd, {}, agent="implementer").action, "deny")
        for cmd in ("docker rmi engine:latest", "docker image rm engine:latest",
                    "docker image remove engine:latest"):
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")
        for cmd in ("docker ps -a", "docker container ls", "docker container inspect engine",
                    "docker stats --no-stream", "docker logs engine", "docker exec engine ls",
                    "docker cp engine:/x y", "docker image ls", "docker container logs engine",
                    "docker inspect --format '{{.State.Restarting}}' engine"):
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")

    def test_every_compose_lifecycle_change_is_denied(self):
        # A live smoke that wants new code in a running engine stops and asks (#611): every
        # compose verb that creates, starts, recreates, or suspends a service is denied.
        for cmd in ("docker compose up -d --force-recreate engine",
                    "docker compose up --build engine", "docker compose kill engine",
                    "docker compose rm -f engine", "docker compose create engine",
                    "docker compose start engine", "docker compose pause engine",
                    "docker compose unpause engine", "docker compose scale engine=2",
                    "docker-compose restart engine", "docker-compose -f x.yml start engine",
                    "docker compose -p astro --profile gpu create engine"):
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "deny")
        for cmd in ("docker compose ps", "docker compose logs engine", "docker compose top",
                    "docker compose images", "docker compose config --services",
                    "docker compose exec engine ls"):
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")


class ReadOnlyAgentTest(unittest.TestCase):
    """Agents in `read_only_agents` run only the read-only allowlist, and comment (#107)."""

    def decide(self, command, agent="reviewer", config=None):
        return policy.evaluate(command, config or {}, agent=agent).action

    def test_reads_and_comments_are_allowed(self):
        for cmd in [
            "gh pr view 3 --json headRefOid,baseRefName,body",
            "gh pr diff 3",
            "gh pr checks 3",
            "gh -R o/r pr view 3",
            "gh pr comment 3 --body-file verdict.md",
            "gh pr review 3 --comment --body-file verdict.md",
            "gh pr review 3 -c -F verdict.md",
            "gh issue view 7",
            "gh run view 99 --json jobs",
            "gh api repos/o/r/pulls/3/comments --paginate",
            "gh api -X GET repos/o/r/pulls/3",
            "git fetch origin abc123",
            "git switch --detach abc123",
            "git diff abc..def",
            "git -C . log --oneline -5",
            "git range-diff dev..abc dev..def",
            "git status --short",
            "git config --get user.name",
            "git worktree list",
            "python3 -m unittest discover -s .agents/policy/tests",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")
        self.assertEqual(self.decide("make test", config={"test_command": "make test"}), "allow")

    def test_writes_are_denied(self):
        for cmd in [
            "gh pr merge 3",
            "gh pr review 3 --approve",
            "gh pr review 3 -a",
            "gh pr review 3 --request-changes -b x",
            "gh pr review 3",
            "gh pr edit 3 --add-label ready",
            "gh pr create --base dev --title x",
            "gh issue create --title x",
            "gh issue comment 7 --body x",
            "gh api -X POST repos/o/r/issues/3/comments -f body=x",
            "gh api repos/o/r/issues/3/comments -f body=x",
            "gh api graphql -f query='query { viewer { login } }'",
            "gh --version --repo o/r",
            "git push origin feat/ticket-1.2-x",
            "git commit -m x",
            "git checkout main",
            "git switch feat/x",
            "git worktree add ../x",
            "git -c alias.st=!sh status",
            "git -c core.pager=sh log",
            "git diff --output=/tmp/x",
            "echo ok && git push origin x",
            "bash -c 'git commit -m x'",
            "echo $(git push origin x)",
            "$GIT push origin x",
            "bash <<EOF\ngit commit -m x\nEOF",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    def test_labels_may_be_listed_and_never_written(self):
        # The Reviewer reads the labels a PR may carry (#794): listing them is a read.
        for cmd in ["gh label list", "gh label list --json name,description --limit 200",
                    "gh -R o/r label list --search policy"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")
        for cmd in ["gh label create policy", "gh label edit policy --color ff0000",
                    "gh label delete policy --yes", "gh label clone o/other"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    def test_every_read_only_git_command_is_allowed(self):
        # Checked against `git help -a` (#129): commands that only read refs, objects, the
        # index, config, or remotes, and print to stdout.
        for cmd in [
            "git grep -n 'def evaluate' abc123 -- .agents/policy",
            "git grep -e pattern --cached",
            "git archive abc123 .agents/policy",
            "git cat-file -p abc123:.agents/policy/policy.py",
            "git ls-tree -r abc123",
            "git ls-files --stage",
            "git merge-base dev abc123",
            "git range-diff dev..abc dev..def",
            "git patch-id --stable",
            "git rev-list --count dev..abc123",
            "git show-ref --heads",
            "git for-each-ref --format='%(refname)' refs/remotes",
            "git blame -L 1,20 .agents/policy/policy.py",
            "git annotate .agents/policy/policy.py",
            "git shortlog -sn dev..abc123",
            "git describe --tags",
            "git name-rev abc123",
            "git diff-tree --no-commit-id -r abc123",
            "git diff-files --name-only",
            "git diff-index --cached HEAD",
            "git whatchanged -3",
            "git show-branch dev abc123",
            "git cherry dev abc123",
            "git ls-remote origin",
            "git worktree list --porcelain",
            "git count-objects -v",
            "git verify-commit abc123",
            "git verify-tag v3.7.0",
            "git check-ignore -v docs/tasks/x.md",
            "git check-attr -a README.md",
            "git check-mailmap 'A <a@b>'",
            "git check-ref-format --branch fix/x",
            "git var GIT_EDITOR",
            "git reflog",
            "git reflog show --date=iso",
            "git stash list",
            "git stash show -p",
            "git remote -v",
            "git remote get-url origin",
            "git notes list",
            "git config get user.name",
            "git config --list",
            "git --version",
            "git version",
            "git --exec-path",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_git_commands_that_can_write_stay_denied(self):
        for cmd in [
            "git archive -o /tmp/base.tar abc123",
            "git archive --output=/tmp/base.tar abc123",
            "git archive -o base.tar abc123",
            "git archive -vobase.tar abc123",
            "git archive --outp=base.tar abc123",
            "git archive -o $TMPDIR/x.tar abc123",
            "git archive -o ~/x.tar abc123",
            "git archive --remote=origin --exec=evil HEAD",
            "git grep -O pattern",
            "git grep -iOvim pattern",
            "git grep --open-files-in-pager=sh pattern",
            "git grep --open=sh pattern",
            "git fetch --upload=evil origin",
            "git cat-file --filters abc123:x",
            "git -c gpg.program=evil verify-commit abc123",
            "git worktree add ../x",
            "git worktree remove ../x",
            "git worktree prune",
            "git reflog expire --all",
            "git reflog delete HEAD@{1}",
            "git stash",
            "git stash push -m x",
            "git stash drop",
            "git remote add x url",
            "git remote set-url origin url",
            "git notes add -m x",
            "git config user.name x",
            "git config set user.name x",
            "git --exec-path=/tmp/evil status",
            "git branch -D x",
            "git tag -d v1",
            "git update-ref refs/heads/x abc",
            "git symbolic-ref HEAD refs/heads/x",
            "git hash-object -w f",
            "git fsck --lost-found",
            "git bisect start",
            "git format-patch -1",
            "git gc",
            "git help log",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    # Review of PR #146, round 1: each finding's examples, denied for the reviewer only.
    REVIEW_FINDINGS = {
        "1: git remote options come before the subcommand": [
            "git remote -v add x y",
            "git remote -v remove origin",
            "git remote --verbose set-url origin x",
            "git remote -v rename origin x",
            "git remote -v prune origin",
            "git remote -v set-head origin -a",
            "git remote -v set-branches origin x",
            "git remote --verbose -v add x y",
        ],
        "2: git -c tar.<format>.command runs a program": [
            "git -c tar.probe.command=evil archive --format=probe HEAD",
            "git archive -o x.tar.probe HEAD",
        ],
        "3: git archive writes only to stdout": [
            "git archive -o /proc/self/cwd/x.tar HEAD",
            "git archive -o /proc/thread-self/cwd/x.tar HEAD",
            "git archive --output=/tmp/x.tar HEAD",
            "git archive --output /tmp/x.tar HEAD",
            "git archive -o /tmp/x.tar HEAD",
            "git archive -vo/tmp/x.tar HEAD",
            "git archive --outp=/tmp/x.tar HEAD",
        ],
        "4: environment config and upload-pack programs": [
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=gpg.program GIT_CONFIG_VALUE_0=evil "
            "git verify-commit HEAD",
            "GIT_CONFIG_PARAMETERS=\"'gpg.program'='evil'\" git verify-commit HEAD",
            "git -c remote.origin.uploadpack=evil ls-remote origin",
            "git ls-remote --upload-pack=evil origin",
            "git ls-remote --upload=evil origin",
            "git ls-remote -h --upload-pack=evil origin",
            "git fetch --upload-pack evil origin",
            "git archive --remote=origin --exec=evil HEAD",
            "git archive --remote origin --ex evil HEAD",
        ],
        "5: --help, -c keys, and environment pagers": [
            "git -c man.viewer=v -c man.v.cmd=evil log --help",
            "git -c core.pager=evil log --help",
            "git -c include.path=/tmp/x log",
            "git -c diff.x.command=evil -c core.attributesFile=/tmp/a diff",
            "git -c filter.x.clean=evil status",
            "git -c core.alternateRefsCommand=evil fetch origin",
            "git -c uploadpack.packObjectsHook=evil fetch origin",
            "git -c user.name=x log",
            "GIT_PAGER=evil git log",
            "GIT_EXTERNAL_DIFF=evil git diff",
            "git grep -h -O pattern",
        ],
        "global options and environment overrides": [
            "git --config-env=core.pager=EVIL log",
            "git --git-dir=/tmp/x log",
            "git --git-dir /tmp/x log",
            "git --work-tree=/tmp/x status",
            "git --work-tree /tmp/x status",
            "git --namespace=x log",
            "git --namespace x log",
            "git --exec-path=/tmp/x log",
            "PAGER=evil git log",
            "GIT_SSH_COMMAND=evil git fetch origin",
            "HOME=/tmp/x git log",
            "FOO=1 git log",
            "env git log",
            "env -i git log",
            "env GIT_PAGER=evil git log",
            "env -u HOME git log",
            "sudo GIT_PAGER=evil git log",
            "export GIT_PAGER=evil; git log",
            "export PAGER=evil && git log",
            "declare -x EDITOR=evil; git log",
            "GIT_PAGER=evil; export GIT_PAGER; git log",
            "export VISUAL; git log",
            "HOME=/tmp/x; git log",
            "typeset -x GIT_DIR=/tmp/x; git status",
            "bash -c 'export GIT_PAGER=evil; git log'",
            "echo $(GIT_PAGER=evil git log)",
        ],
        "git config reads check every argument": [
            "git config --get a.b --add",
            "git config --get a.b --unset",
            "git config --list --add a.b c",
            "git config a.b",
            "git config --file /tmp/x --list",
            "git config --blob HEAD:x --list",
            "git config --local user.name x",
        ],
        # Round 2: a git or gh line changes no environment, whatever the variable's name.
        "round 2: environment changes on a git or gh line, any name": [
            "export G\"IT_SSH_COMMAND\"=evil; git fetch origin",
            "export GIT\\_SSH_COMMAND=evil; git fetch origin",
            "export G\"IT_EXTERNAL_DIFF\"=evil; git diff HEAD~1",
            "v=GIT_SSH_COMMAND; export $v=evil; git fetch origin",
            "X=GIT_SSH_COMM; export ${X}AND=evil; git fetch origin",
            "export P\"ATH\"=/tmp/evil:$PATH; git log",
            "export \"GIT_PAGER=x\"; git log",
            "declare -x 'PAGER'=x; git log",
            "unset GIT_DIR; git log",
            "set -a; GIT_PAGER=x; git log",
            "set -o allexport; git log",
            # A push that names its branch: a bare push asks for its own reason (#410).
            "shopt -s expand_aliases; alias g=git; g push origin feat/x",
            "source ./x; git log",
            ". ./x; git log",
            "eval x; git log",
            "enable -f ./x.so y; git log",
            "builtin export GIT_PAGER=x; git log",
            "command export GIT_PAGER=x; git log",
            "hash -p /tmp/evil git; git log",
            "readonly X=1; git log",
            "local X=1; git log",
            "typeset X=1; git log",
            "read PATH <<< /tmp/evil; git log",
            "readarray PATH <<< /tmp/evil; git log",
            "mapfile PATH <<< /tmp/evil; git log",
            "printf -v PATH /tmp/evil; git log",
            "getopts a PATH; git log",
            "sha=$(gh pr view 1 --json headRefOid -q .headRefOid); git log $sha",
            "PATH=/tmp/evil:$PATH; git log",
            "PATH+=:/tmp/evil; git log",
            "a[0]=x; git log",
            "G\"IT_PAGER\"=x; git log",
            "$v=x; git log",
            "if true; then GIT_PAGER=x; fi; git log",
            "git log; export GIT_PAGER=x",
            "cd x && export GIT_PAGER=x && git log",
            "bash -c 'export G\"IT_PAGER\"=x; git log'",
            "bash -c 'v=x; git log'",
            "echo $(export GIT_PAGER=x; git log)",
            "GH_PAGER=evil; gh pr view 1",
            "export GH_TOKEN=x; gh pr comment 1 --body x",
        ],
    }

    def test_each_review_finding_is_denied_for_the_reviewer(self):
        for finding, commands in self.REVIEW_FINDINGS.items():
            for cmd in commands:
                with self.subTest(finding=finding, cmd=cmd):
                    self.assertEqual(self.decide(cmd), "deny")

    # Settings whose command the policy cannot read: they ask every other caller (#199).
    UNREAD_FINDINGS = {
        "GIT_CONFIG_PARAMETERS=\"'gpg.program'='evil'\" git verify-commit HEAD",
        "git -c include.path=/tmp/x log",
        "git --config-env=core.pager=EVIL log",
        "git --exec-path=/tmp/x log",
        # `export NAME` without `=` exports a value the policy does not track.
        "GIT_PAGER=evil; export GIT_PAGER; git log",
        "export VISUAL; git log",
        # An expanded name may be any listed variable (#264).
        "v=GIT_SSH_COMMAND; export $v=evil; git fetch origin",
        "X=GIT_SSH_COMM; export ${X}AND=evil; git fetch origin",
    }

    def test_the_main_session_decides_the_review_findings_as_before(self):
        for commands in self.REVIEW_FINDINGS.values():
            for cmd in commands:
                for agent in (None, "implementer"):
                    with self.subTest(cmd=cmd, agent=agent):
                        self.assertEqual(self.decide(cmd, agent=agent),
                                         "ask" if cmd in self.UNREAD_FINDINGS else "allow")

    def test_plain_reads_stay_allowed(self):
        for cmd in [
            "git log",
            "git grep x",
            "git archive HEAD",
            "git archive --format=tar HEAD .agents",
            "git remote",
            "git remote -v",
            "git remote --verbose",
            "git remote -v show origin",
            "git remote show -n origin",
            "git remote get-url origin",
            "git -C . log",
            "git ls-remote -h origin",
            "git log --help",
            "git push --help",
            "git push -h",
            "git --help",
            "git var GIT_EDITOR",
            "git fetch origin main",
            "echo $HOME; git log",
            "echo \"$PATH\" && git -C . log",
            "cd x && git log",
            "cd x; git status",
            "echo a=b; git log -S 'a=b' --grep \"x=y\"",
            "printf '%s\\n' x; git log",
            "git reflog --all",
            "git reflog HEAD",
            "git reflog show --all",
            "git notes --ref=x list",
            "git notes --ref x show HEAD",
            "git config --get-color color.diff.new red",
            "git config --get-colorbool color.ui",
            "git config --local --get user.name",
            "git config --show-origin --list",
            "git config -z --get-regexp '^user'",
            "git config --type=bool --get core.bare",
            "git config --list --name-only",
            "git config --show-scope -l",
            "git config list",
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_read_options_named_like_risky_ones_stay_allowed(self):
        for cmd in ["git diff --text", "git rev-list --filter=blob:none --objects HEAD",
                    "git diff --output-indicator-new=+ HEAD"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_the_reason_names_the_command(self):
        decision = policy.evaluate("git push origin x", {}, agent="reviewer")
        self.assertIn("git push", decision.reason)
        self.assertIn("read-only", decision.reason)

    def test_the_reason_states_the_allowlist_rule_not_gh_and_git_only(self):
        # #1047: the denial a reviewer reads names the allowlist of template ADR 0016, which
        # judges every command it runs, and where that allowlist is stated.
        for cmd in ["git push origin x", "gh pr merge 3", "gh pr review 3 --approve",
                    "git commit -m x", "gh api -X POST repos/o/r/issues -f title=x"]:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent="reviewer")
                self.assertEqual(decision.action, "deny")
                flat = " ".join(decision.reason.replace("`", "").split())
                self.assertNotIn("read-only gh and git commands", flat)
                self.assertIn("template ADR 0016", flat)
                self.assertIn("every command", flat)
                self.assertIn("Commands You May Run", flat)
                self.assertIn("gh pr comment", flat)

    def test_other_programs_keep_the_shared_policy(self):
        self.assertEqual(self.decide("docker compose down"), "deny")
        self.assertEqual(self.decide("docker compose down", agent=None), "deny")
        self.assertEqual(self.decide("pytest -q", config={"test_command": "pytest -q"}), "allow")
        self.assertEqual(self.decide("pytest -q"), "deny")  # not allowlisted (template ADR 0016)
        self.assertEqual(self.decide("export GIT_PAGER=x; ls"), "deny")

    def test_other_agents_and_the_main_session_are_not_restricted(self):
        for agent in (None, "implementer", "Explore"):
            with self.subTest(agent=agent):
                self.assertEqual(self.decide("git commit -m x", agent=agent), "allow")
                self.assertEqual(self.decide("gh pr create --title x", agent=agent), "allow")

    def test_the_restricted_agents_come_from_config(self):
        config = {"read_only_agents": ["auditor"]}
        self.assertEqual(self.decide("git commit -m x", agent="auditor", config=config), "deny")
        self.assertEqual(self.decide("git commit -m x", agent="reviewer", config=config), "allow")
        self.assertEqual(self.decide("git commit -m x", config={"read_only_agents": []}), "allow")


class ReadOnlyAllowlistTest(unittest.TestCase):
    """For read-only agents, every line is a sequence of plain commands from an allowlist
    (template ADR 0016, #148, round 1 of #166). Everything else is denied."""

    def decide(self, command, agent="reviewer"):
        return policy.evaluate(command, {}, agent=agent).action

    # The open cases of #148 (round 3 of #146) whose git runs as its own word on the line, and
    # a corpus of shell constructs: each is denied for the reviewer.
    DENIED = {
        "round 3 of #146: loops, let, and command words built at run time": [
            "for HOME in /tmp/x; do git fetch origin; done",
            "select HOME in /tmp/x; do git fetch origin; done",
            "let HOME=5; git fetch origin",
            "$(echo export) HOME=/tmp/x; git fetch origin",
            "`echo export` HOME=/tmp/x; git fetch origin",
            "ex{p,}ort HOME=/tmp/x; git fetch origin",
            "expor[t] HOME=/tmp/x; git fetch origin",
        ],
        "wrappers named in #148 that run git as a word": [
            "find . -exec git push origin x \\;",
            "find . -execdir git push origin x \\;",
            "find . -ok git push origin x \\;",
            "stdbuf -o0 git push origin x",
            "setsid git push origin x",
            "flock /tmp/l git push origin x",
            "watch git push origin x",
            "parallel git ::: log",
            "runuser -u me -- git push origin x",
            "chroot / git push origin x",
            "unshare git push origin x",
            "nsenter -t 1 git push origin x",
            "ionice -c 3 git push origin x",
            "chrt 0 git push origin x",
            "taskset 1 git push origin x",
            "numactl -N 0 git push origin x",
            "systemd-run git push origin x",
            "busybox env git log",
            "source ./x; git log",
            ". ./x; git log",
        ],
        "loops, conditionals, groups, and functions": [
            "while true; do git log; done",
            "until false; do git log; done",
            "for x in a; do git log; done",
            "if true; then git log; fi",
            "if git log; then echo x; fi",
            "case x in x) git log;; esac",
            "f() { git log; }; f",
            "function f { git log; }; f",
            "coproc git log",
            "{ git log; }",
            "(git log)",
            "! git log",
            "time -p git log",  # the bare keyword is judged as its command (#1240)
            "[[ -n x ]] && git log",
        ],
        "arithmetic and parameter operators": [
            "(( x=1 )); git log",
            "echo $((HOME=1)); git log",
            "echo $[HOME=1]; git log",
            "echo ${HOME:=/tmp/x}; git log",
            "echo ${HOME=/tmp/x}; git log",
            "echo \"${x[$(git push origin x)]}\"; git log",
            "echo ${!x}; git log",
        ],
        "builtins and assignments": [
            "eval git log",
            "exec git log",
            "command git log",
            "builtin cd x; git log",
            "trap 'echo x' EXIT; git log",
            "alias g=git; git log",
            "export X=1; git log",
            "X=1 git log",
            "X=1; git log",
            "declare X=1; git log",
            "printf -v X y; git log",
            "read X <<< y; git log",
            "mapfile X < /tmp/x; git log",
            "shopt -s extglob; git log",
            "set -a; git log",
            "unset X; git log",
            "hash -r; git log",
        ],
        "background jobs, process substitution, and odd operators": [
            "git log &",
            "git log & echo x",
            "git log |& cat",
            "cat <(git log)",
            "git log > >(cat)",
            "diff <(git show a:x) <(git show b:x)",
            "git log ;; echo x",
        ],
        "command words that are not allowed literals": [
            "/usr/bin/git log",
            "\"$(echo git)\" push origin x",
            "$GIT log",
            "git log | tee /tmp/x",
            "git log | xargs echo",
            "git log | sh",
            "git log | bash -s",
            "git log | python3 -",
            "git log | python3",
            "python3 -c 'print(1)'; git log",
            "make test; git log",
            "git archive --format=tar HEAD | tar -xO -f - x",
            "timeout 60 git fetch origin",
            "nice -n 5 git log",
            "env git log",
            "sudo git log",
            "git log; mkdir x",
            "git log | awk '{print}'",
            "git log | sed -n 1p",
        ],
        "arguments the program reads as options it should not get": [
            "git fetch $(echo --upload-pack=evil) origin",
            "git log $(gh pr view 1 --json headRefOid -q .headRefOid)",
            "git log `echo --output=x`",
            "git log $X",
            "git log *",
            "git diff -- ?",
            "gh pr view $(echo 1)",
            "cd $(mktemp -d) && git log",
            "git log | sort -o /tmp/x",
            "git log | sort --output=x",
            "git log | sort --compress-program=evil",
            "git log | sort -uo x",
            "git log | uniq - out.txt",
            "git log | uniq -c - out.txt",
            "find . -delete; git log",
            "find . -fprint x; git log",
            "find . -fls x; git log",
            "find . -okdir rm {} \\;; git log",
            "printf $X; git log",
            "git log | printf -v X",
        ],
        "writes into the repository or to paths that are not literal": [
            "git log > out.txt",
            "git log >> notes/x.md",
            "git show a:b > .git/hooks/pre-commit",
            "git show a:b > /tmp/x/.git/hooks/pre-commit",
            "git log > /tmp/../home/x",
            "git log > $HOME/x",
            "git log > ~/x",
            "git log > /tmp/$(echo x)",
            "git log > /tmp/*",
            "git log >| x",
            "git log &> x",
            "git log &>> x",
            "git log 2> x",
            "git log >& x",
            "git log <> x",
            "git log 3>x",
            "git log>x",
            "{x}>/tmp/a git log",
            "git log > /home/me/repo/x",
            "rm -rf .git; git log",
            "rm x; git log",
            "rm /tmp/$X; git log",
            "rm /tmp/*; git log",
            "rm /tmp; git log",
            "rm -rf /tmp/; git log",
            "rm $(echo /tmp/x); git log",
        ],
        "heredoc bodies the shell expands": [
            "cat <<EOF\n${HOME:=x}\nEOF\ngit log",
            "cat <<EOF\n$((HOME=1))\nEOF\ngit log",
            "cat <<EOF\n$(git push origin x)\nEOF\ngit log",
            "cat <<EOF\n$(export X=1)\nEOF\ngit log",
        ],
        "comments read as bash reads them": [
            "git log a\\ #x; git push origin x",
            "git log \\\n#'\ngit push origin x\n'",
            "git log #x\ngit push origin x",
        ],
        "git spelled so that no word reads git (round 1 of #166)": [
            "for HOME in /tmp; do /usr/bin/gi[t] fetch origin; done",
            "for HOME in /tmp; do $(printf '\\x67it') fetch origin; done",
            "/usr/bin/gi[t] push origin HEAD",
            "/usr/bin/g?? push origin HEAD",
            "$(printf '\\x67it') push origin HEAD",
            "/usr/lib/git-core/git-push origin HEAD",
            "gi? push origin HEAD",
            "[g]it push origin HEAD",
            "g\\it fetch origin",
            "\"g\"it fetch origin",
            "${G} push origin HEAD",
            "$G push origin HEAD",
            "$(echo git) push origin HEAD",
            "`echo git` push origin HEAD",
            "git-receive-pack .",
            "git-upload-pack .",
            "env -i /usr/bin/git push origin HEAD",
            "{gi,x}t fetch origin",
            "c?t /tmp/x",
            "'cat' /tmp/x",
            "\\cat /tmp/x",
        ],
        "mktemp outside the temporary directories": [
            "mktemp -p . x.XXXXXX",
            "mktemp -d .git/refs/heads/XXXXXX",
            "mktemp x.XXXXXX",
            "mktemp -d x.XXXXXX",
            "mktemp --tmpdir=. x.XXXXXX",
            "mktemp --tmpdir . x.XXXXXX",
            "mktemp --tmp=/tmp x.XXXXXX",
            "mktemp -p /home/me x.XXXXXX",
            "mktemp -p /tmp ../x.XXXXXX",
            "mktemp -p /tmp a/x.XXXXXX",
            "mktemp -p/home/me x.XXXXXX",
            "mktemp -dp . x.XXXXXX",
            "mktemp /tmp/../home/me/x.XXXXXX",
            "mktemp /tmp/x/.git/XXXXXX",
            "mktemp /tmp/$X.XXXXXX",
            "mktemp --suffix=.md",
            "mktemp -t x.XXXXXX",
            "mktemp /tmp/a.XXXXXX /tmp/b.XXXXXX",
        ],
        "python3 that runs code the allowlist does not name": [
            "python3",
            "python3 -",
            "python3 /dev/stdin",
            "python3 /dev/fd/0",
            "python3 /proc/self/fd/0",
            "python3 scripts/review_delta.py 1 --since abc",
            "python3 scripts/review_base.py 1 --head 0123456789abcdef0123456789abcdef01234567",
            "scripts/review_base.py 1 --head 0123456789abcdef0123456789abcdef01234567",
            "python3 ./x.py",
            "python3 x.py",
            "python3 /home/me/x.py",
            "python3 /tmp/../home/me/x.py",
            "python3 /tmp/x/.git/x.py",
            "python3 /tmp/*.py",
            "python3 -I /tmp/x.py",
            "python3 -c 'print(1)'",
            "python3 -m http.server",
            "python3 -m unittest2",
            "/usr/bin/python3 -m unittest",
            "python -m unittest",
        ],
        "sort that writes a file": [
            "sort -T /tmp x",
            "sort -T. x",
            "sort -rT . x",
            "sort --temporary-directory=. x",
            "sort --temporary-directory . x",
            "sort --temp=. x",
            "sort -o /tmp/x y",
            "sort --output=/tmp/x y",
            "sort --outp=/tmp/x y",
        ],
        "lines without git or gh that run anything else": [
            "make test",
            "pytest -q",
            "timeout 600 python3 -m unittest",
            "ls | tee x",
            "for f in a b; do echo $f; done",
            "sed -i s/a/b/ x",
            "touch x",
            "cp /tmp/a b",
            "bash x.sh",
            "sh -c 'echo x'",
            "node x.js",
            "X=1",
            "export X=1",
            "mkdir x",
            "mkdir -p .git/x",
            "mkdir -m 777 /tmp/x",
            "mkdir /tmp/x/../../home/me/x",
            "./scripts/sync-claude-skills.sh --check",
            "scripts/sync-claude-skills.sh",
            "scripts/sync-claude-skills.sh --check --verbose",
            "bash scripts/sync-claude-skills.sh --check",
            "scripts/review_delta.py 1 --since abc",
            "echo x > x",
            "cat /tmp/a > x",
        ],
        "git or gh writes stay denied in an allowed shape": [
            "git log && git push origin x",
            "echo $(git push origin x)",
            "echo `gh pr merge 1`",
            "git fetch origin && gh pr review 1 --approve",
        ],
    }

    # The commands the reviewer's procedures tell it to run (.claude/agents/reviewer.md,
    # agent-delivery Section 3), and plain reads on a git or gh line: each stays allowed.
    ALLOWED = {
        "the reviewer's procedure": [
            "gh pr view 149 --json headRefOid,baseRefName,body",
            "gh pr view 149 --json headRefOid",
            "gh pr diff 149",
            "gh pr checks 149",
            "git fetch origin abc1234",
            "git fetch origin feat/sprint-8-allowlist",
            "git switch --detach abc1234",
            "git diff abc1234..def5678",
            "git fetch origin dev",
            "git show origin/dev:docs/program/agent-delivery.md",
            "git show origin/dev:scripts/review_delta.py > /tmp/tmp.Ab12Cd/review_delta.py",
            "git show origin/dev:scripts/lib/__init__.py > /tmp/tmp.Ab12Cd/lib/__init__.py",
            "git show origin/dev:scripts/lib/patch_identity.py "
            "> /tmp/tmp.Ab12Cd/lib/patch_identity.py",
            "git diff --name-only origin/dev...HEAD -- scripts/review_delta.py "
            "scripts/lib/__init__.py scripts/lib/patch_identity.py",
            "mktemp",
            "mktemp -d",
            "mktemp /tmp/review-149-XXXXXX",
            "mkdir /tmp/tmp.Ab12Cd/lib",
            "cat <<'EOF' > /tmp/review-149-k3Jq8Z\n1. a finding\n\n" + "REVIEW-VERDICT"
            + ": CHANGES\nREVIEWED-HEAD: abc1234def56\nEOF",
            "python3 /tmp/tmp.Ab12Cd/review_delta.py 149 --since abc1234",
            "rm -r /tmp/tmp.Ab12Cd",
            # The base check (template ADR 0026): the base's copy, run from a mktemp directory.
            "git show origin/dev:scripts/review_base.py > /tmp/tmp.Ef34Gh/review_base.py",
            "git diff --name-only origin/dev...HEAD -- scripts/review_base.py",
            "git rev-parse HEAD",
            "python3 /tmp/tmp.Ef34Gh/review_base.py 149 --head "
            "0123456789abcdef0123456789abcdef01234567",
            "python3 /tmp/tmp.Ef34Gh/review_base.py 149 --head "
            "0123456789abcdef0123456789abcdef01234567 --test tests.test_x.T.test_y "
            "--gate test_command --timeout 570",
            "rm -r /tmp/tmp.Ef34Gh",
            "rm /tmp/review-149-k3Jq8Z",
            "python3 -m unittest discover -s .agents/policy/tests",
            "python3 -m unittest discover -s tests",
            "scripts/sync-claude-skills.sh --check",
            "gh pr comment 149 --body-file /tmp/review-149-k3Jq8Z",
            "gh pr review 149 --comment --body-file /tmp/review-149-k3Jq8Z",
            "gh pr view 149 --json headRefOid -q .headRefOid",
            "gh issue view 148 --comments",
        ],
        "plain reads joined by &&, ||, ;, or |": [
            "git fetch origin dev && git diff origin/dev...HEAD --stat",
            "git log --oneline -5 | head -3",
            "gh pr view 1 --json body -q .body | grep -n x",
            "git diff a..b | wc -l",
            "cd /tmp/x && git status --short",
            "cd .. && git status",
            "git log 2>&1 | tail -5",
            "git log > /dev/null 2>&1",
            "git log 2>/dev/null || true",
            "git log --format=%H -1; echo done",
            "echo $(git rev-parse HEAD)",
            "echo \"$(gh pr view 1 --json headRefOid -q .headRefOid)\"",
            "git log | sort | uniq -c",
            "git log | sort -k2 -t, -rn",
            "git ls-files | uniq -c -",
            "test -d /tmp/x && git status",
            "[ -f x ] || git status",
            "git status; true",
            "false || git status",
            "pwd && git rev-parse --abbrev-ref HEAD",
            "git ls-files | grep -c py",
            "find .agents -name '*.py' -newer x; git status",
            "ls -la; git status",
            "jq -r .x /tmp/a.json && gh pr view 1",
            "cat /tmp/x | gh pr view 1",
            "git diff a b | diff - /tmp/x",
            "git log | cut -d' ' -f1 | tr a-z A-Z",
            "git show a:b > /tmp/x/b && diff /tmp/x/b b",
            "echo $HOME; git log",
            "rm /tmp/review-1-abc && git status",
            "rm -f -- /tmp/a /var/tmp/b; git status",
            "python3 /tmp/x/review_delta.py 1 --since abc && git status",
            "python3 -m unittest discover -s tests 2>&1 | tail -3; git status --short",
            "mktemp -d && git fetch origin dev",
            "printf '%s\\n' a | grep a; git log",
            "git log -1 --format=%B <<< x",
            "git show a:b >> /tmp/x/log.txt",
            "cat <<'EOF' > /tmp/x/body.md\n$(not run) ${x:=y}\nEOF\ngh pr view 1",
            "cat <<EOF > /tmp/x/body.md\nplain $HOME text\nEOF\ngh pr view 1",
            "git log \\\n  --oneline",
            "git log\ngit status",
            "git log HEAD@{1}",
            "git log -- 'docs/*.md'",
            "git diff origin/dev...HEAD -- docs/x.md",
            "git log # a note (with parentheses); and more",
            "git log -S a\\ b 2>/tmp/x/err.txt",
        ],
        "lines without git or gh that a reviewer runs": [
            "cat .agents/policy/policy.py",
            "grep -n allowlist .agents/decisions/0016-read-only-allowlist.md",
            "ls -la .agents/policy",
            "head -20 x | wc -l",
            "find . -name '*.md'",
            "python3 -m unittest",
            "python3 -m unittest discover -s .agents/policy/tests -v",
            "python3 -m unittest discover -s tests 2>&1 | tail -5",
            "scripts/sync-claude-skills.sh --check",
            "python3 /tmp/tmp.Ab12Cd/review_delta.py 149 --since abc1234",
            "python3 /var/tmp/x/check.py",
            "mktemp -d /tmp/review-XXXXXX",
            "mktemp -p /tmp review-149-XXXXXX",
            "mktemp --tmpdir=/tmp review-149-XXXXXX",
            "mktemp -dq",
            "mktemp -u",
            "mkdir -p /tmp/tmp.Ab12Cd/lib",
            "sort -k2 /tmp/x",
            "sort -t, -k1 -rn /tmp/x | uniq -c",
            "sort -S 1M /tmp/x",
            "echo done",
            "printf '%s\\n' a b > /tmp/x/list.txt",
        ],
    }

    # Allowed for the reviewer before template ADR 0016 and denied since (#148).
    NOW_DENIED = [
        "git archive --format=tar abc123 | tar -xO -f - .agents/policy/policy.py",
        "timeout 60 git fetch origin",
        "git log $(gh pr view 1 --json headRefOid -q .headRefOid)",
        "printf '%s\\n' x; nice -n 5 git log",
        "\\git log",
        "'git' log",
        "make test",
        "timeout 600 python3 -m unittest",
        "mktemp -p . x.XXXXXX",
        "python3 /dev/stdin",
        "sort -T . x",
    ]

    def test_every_construct_in_the_corpus_is_denied_for_the_reviewer(self):
        for group, commands in self.DENIED.items():
            for cmd in commands:
                with self.subTest(group=group, cmd=cmd):
                    self.assertEqual(self.decide(cmd), "deny")

    def test_the_reviewer_procedure_and_plain_reads_stay_allowed(self):
        for group, commands in self.ALLOWED.items():
            for cmd in commands:
                with self.subTest(group=group, cmd=cmd):
                    self.assertEqual(self.decide(cmd), "allow")

    def test_the_forms_the_allowlist_removes_are_denied(self):
        for cmd in self.NOW_DENIED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    def test_the_reason_names_the_allowlist(self):
        decision = policy.evaluate("for HOME in /tmp/x; do git fetch origin; done", {},
                                   agent="reviewer")
        self.assertIn("for", decision.reason)
        self.assertIn("template ADR 0016", decision.reason)

    def test_a_line_without_git_or_gh_names_the_allowlist(self):
        decision = policy.evaluate("make test", {}, agent="reviewer")
        self.assertEqual(decision.action, "deny")
        self.assertIn("make is not an allowed command", decision.reason)
        self.assertIn("template ADR 0016", decision.reason)

    def test_a_command_word_that_is_not_a_plain_literal_names_why(self):
        for cmd, why in [("/usr/bin/gi[t] push origin HEAD", "glob"),
                         ("{ca,x}t /tmp/x", "expansion"),
                         ("\"g\"it fetch origin", "quot"),
                         ("$(echo git) push origin HEAD", "expansion")]:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent="reviewer")
                self.assertEqual(decision.action, "deny")
                self.assertIn(why, decision.reason)

    def test_the_configured_gate_commands_are_allowed_exactly(self):
        config = {"test_command": "make test", "lint_command": "ruff check .",
                  "coverage_command": "{{COVERAGE_COMMAND}}", "integration_test_command": ""}
        for cmd in ["make test", "ruff check .", "  make test  "]:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, config, agent="reviewer").action, "allow")
        for cmd in ["make test && make deploy", "make test; git push origin x", "make deploy",
                    "make test > x", "{{COVERAGE_COMMAND}}", "ruff check . --fix", ""]:
            with self.subTest(cmd=cmd):
                expected = "allow" if cmd == "" else "deny"
                self.assertEqual(policy.evaluate(cmd, config, agent="reviewer").action, expected)

    def test_a_configured_gate_command_keeps_the_read_only_rules(self):
        config = {"test_command": "git push origin x"}
        self.assertEqual(policy.evaluate("git push origin x", config, agent="reviewer").action,
                         "deny")

    def test_other_agents_decide_the_corpus_as_the_main_session(self):
        commands = [cmd for group in (self.DENIED, self.ALLOWED) for cmds in group.values()
                    for cmd in cmds] + self.NOW_DENIED
        # A git hook write, or a write whose destination a substitution that may print any
        # text builds (`/tmp/$(echo x)`), is denied to every agent, not to the main session
        # (#942), with the reason of what it is (#1286, #1321).
        git_dir_writes = {
            "git show a:b > .git/hooks/pre-commit": GIT_PROGRAM_WRITE_REASONS["hook"],
            "git show a:b > /tmp/x/.git/hooks/pre-commit": GIT_PROGRAM_WRITE_REASONS["hook"],
            # The reason names the word the policy could not read (#1860, AC5).
            "git log > /tmp/$(echo x)": unread_destination_reason("/tmp/$(...)"),
        }
        self.assertLessEqual(set(git_dir_writes), set(commands))
        for cmd in commands:
            with self.subTest(cmd=cmd):
                main = policy.evaluate(cmd, {})
                if cmd in git_dir_writes:
                    self.assertEqual(policy.evaluate(cmd, {}, agent="implementer").reason,
                                     git_dir_writes[cmd])
                    continue
                agent = policy.evaluate(cmd, {}, agent="implementer")
                if agent.reason == policy.OPEN_LINE_REASON:
                    # A line that ends with a quote still open is asked of the main session
                    # and denied to a subagent (#1026).
                    self.assertIn(main.action, ("ask", "deny"))
                    continue
                self.assertEqual(agent, main)
                self.assertEqual(self.decide(cmd, agent=None), main.action)


class ReadOnlyListingTest(unittest.TestCase):
    """Read forms of `git tag`, and `cmp` and `comm`, are allowed for read-only agents (#173,
    template ADR 0016); every form that creates, deletes, or signs a tag is not."""

    ALLOWED = [
        "git tag",
        "git tag --points-at HEAD",
        "git tag --points-at=abc123",
        "git tag --points-at abc123 v*",
        "git tag -l",
        "git tag -l v1.*",
        "git tag --list v1.* v2.*",
        "git tag --contains abc123",
        "git tag -l --no-contains abc123",
        "git tag -l --merged dev",
        "git tag --list --no-merged=dev",
        "git tag -l --sort=-creatordate",
        "git tag --list --sort -creatordate",
        "git tag --contains abc123 --sort v1",
        "git tag -l --format='%(refname:short)'",
        "git tag -n",
        "git tag -n5 v1.*",
        "git tag -l -- v1",
        "git tag --points-at HEAD | head -1",
        "cmp a b",
        "cmp -s /tmp/a /tmp/b",
        "cmp -l -n 100 -i 10 a b",
        "cmp -b --verbose a b 2 3",
        "comm a b",
        "comm -12 --check-order a b",
        "comm -3 --output-delimiter=, a b",
        "comm -z --total a b",
    ]
    DENIED = [
        "git tag v1",
        "git tag v1 abc123",
        "git tag -d v1",
        "git tag --delete v1",
        "git tag -f v1 x",
        "git tag --force v1 x",
        "git tag -a v1 -m x",
        "git tag -s v1",
        "git tag -u key v1",
        "git tag -m x v1",
        "git tag -F msg v1",
        "git tag -e v1",
        "git tag -l -d v1",
        "git tag --list -d v1",
        "git tag --points-at HEAD -f v1",
        "git tag --format=x v1",
        "git tag --format x v1",
        "git tag --sort=x v1",
        "git tag -- v1",
        "git tag --create-reflog v1",
        "git tag -ld v1",
        "git tag -lf v1",
        "git tag -nd v1",
        "git tag -nx",
        "git tag --poi HEAD",
        "git tag --list --cleanup=strip v1",
        "git tag -v v1",
        "git tag -i v1",
        "git tag --points-at HEAD > out",
        "git tag --points-at $(echo HEAD)",
        "git tag --list $P",
        "cmp a b > out",
        "comm a b > out",
        "cm[p] a b",
        "\\cmp a b",
    ]

    # Lists whose first word is not -l, --list, -n, --contains, or --points-at: git runs them in
    # list mode, so the tag gate (AGENTS.md Section 5) passes them for every caller (#193).
    LISTED = [
        "git tag --merged dev",
        "git tag --no-merged=dev",
        "git tag --no-contains abc123",
        "git tag --sort=-creatordate",
        "git tag --sort -creatordate --merged dev",
        "git tag --format='%(refname:short)' --list",
        "git tag v1.* --list",
        "git --no-pager tag --merged dev",
    ]
    # Forms the tag gate keeps asking the main session and other agents about: a tag name to
    # create (`--sort` and `--format` do not switch git to list mode), a delete, a force, a
    # sign, and an abbreviation the parser does not read.
    KEPT = [
        "git tag v1",
        "git tag --sort=x v1",
        "git tag --format x v1",
        "git tag -d v1",
        "git tag --delete v1",
        "git tag -f v1 x",
        "git tag -s v1",
        "git tag -- v1",
        "git tag --merg dev",
        "git tag --no-merged dev -d v1",
    ]

    def decide(self, command, agent="reviewer"):
        return policy.evaluate(command, {}, agent=agent).action

    def test_list_forms_pass_the_tag_gate_for_every_caller(self):
        for cmd in self.LISTED:
            for agent in (None, "implementer", "reviewer"):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent=agent), "allow")

    def test_the_tag_gate_keeps_asking_for_other_forms(self):
        for cmd in self.KEPT:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, agent=None), "ask")
                self.assertEqual(self.decide(cmd, agent="implementer"), "ask")
                self.assertEqual(self.decide(cmd), "deny")

    def test_read_forms_are_allowed_for_the_reviewer(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_writing_forms_are_denied_for_the_reviewer(self):
        for cmd in self.DENIED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    def test_other_agents_decide_as_the_main_session(self):
        for cmd in self.ALLOWED + self.DENIED + self.LISTED + self.KEPT:
            with self.subTest(cmd=cmd):
                main = policy.evaluate(cmd, {})
                self.assertEqual(policy.evaluate(cmd, {}, agent="implementer"), main)
        for cmd in ("git tag v1", "git tag -a v1 -m x", "git tag -f v1 x"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, agent=None), "ask")


class ReviewerReadCommandsTest(unittest.TestCase):
    """Read-only commands a project can give its reviewers (#231, template ADR 0016 amendment
    of 2026-10-21): a gate followed by one trimming pipe, `review_commands`, `man` with a
    non-interactive pager, and `python3 -m json.tool` on one input file."""

    CONFIG = {"test_command": "make test-gate", "lint_command": "ruff check .",
              "review_commands": ["node --test *", "TEST_BASE=dev make test-gate",
                                  "python3 -m pytest *", "make lint-one",
                                  "./scripts/check-docs.sh *"]}

    ALLOWED = [
        "make test-gate | tail -n 40",
        "make test-gate | tail -n40",
        "make test-gate | tail -40",
        "make test-gate | head -20",
        "make test-gate | head -n 5",
        "make test-gate 2>&1 | tail -n 40",
        "ruff check . | head -n 20",
        "  make test-gate | tail -n 40  ",
        "node --test",
        "node --test tests/js/x.test.mjs",
        "node --test --test-name-pattern 'a b' tests/js/x.test.mjs",
        "TEST_BASE=dev make test-gate",
        "python3 -m pytest tests/test_x.py -k one",
        "make lint-one",
        "./scripts/check-docs.sh docs/README.md",
        "man -P cat 5 proc",
        "man -Pcat 5 proc",
        "man --pager=cat podman-run",
        "man --pager cat 1 systemd.unit",
        "MANPAGER=cat man 5 proc",
        "MANPAGER=cat man -a printf",
        "man -P cat -s 5 proc",
        "man -P cat -k mount",
        "man -P cat -f mount",
        "man -P cat -w proc",
        "MANPAGER=cat man 5 proc | grep -n hidepid",
        "python3 -m json.tool .agents/config.json",
        "python3 -m json.tool --sort-keys .agents/config.json",
        "python3 -I -m json.tool .agents/config.json",
        "python3 -m json.tool < .agents/config.json",
        "python3 -m json.tool .agents/config.json > /dev/null",
        "tail -n 5 CHANGELOG.md",
    ]

    DENIED = {
        "a trimming pipe followed by anything else, or another pipe": [
            "make test-gate | tail -n 40 | sh",
            "make test-gate | tail -n 40; git push origin x",
            "make test-gate | tail -n 40 && make deploy",
            "make test-gate | tail -n 40 > out.txt",
            "make test-gate | tail -n 40 &",
            "make test-gate | tail -f",
            "make test-gate | tail -F",
            "make test-gate | tail -n 40 -f",
            "make test-gate | tail --follow",
            "make test-gate | tee out.txt",
            "make test-gate | sh",
            "make test-gate | tail -n $(id)",
            "make test-gate | tail -40f",
            "make test-gate | tail -f40",
            "make test-gate | tail -+40",
            "make test-gate | tail -0x10",
            "make test-gate | tail -40 file",
            "make test-gate | tail $(printf %s -f)",
            "make test-gate | tail -n `printf 4`",
            "make test-gate | tail -n $N",
            "make test-gate | tail -n ${N}",
            "make test-gate | tail -n '4'",
            "make test-gate | head -n \"$N\"",
            "make test-gate | tail -n 4\ngit push origin x",
            "make test-gate > out.txt | tail -n 4",
            "make test-gate-x | tail -n 4",
            "make test-gate |& tail -n 4",
            "cd /tmp/x && make test-gate",
            "cd /tmp/x && make test-gate | tail -n 4",
        ],
        "tail that follows a file": [
            "tail -f CHANGELOG.md",
            "tail -F CHANGELOG.md",
            "tail -fn 5 CHANGELOG.md",
            "tail -5f CHANGELOG.md",
            "tail +5f CHANGELOG.md",
            "tail --follow=name CHANGELOG.md",
            "tail --fo CHANGELOG.md",
            "git log | tail -f",
        ],
        "tail with an argument the shell expands or globs": [
            "tail $(printf %s -f) CHANGELOG.md",
            "tail `printf %s -f` CHANGELOG.md",
            "tail $FOLLOW CHANGELOG.md",
            "tail ${FOLLOW} CHANGELOG.md",
            "tail -n 5 \"$F\"",
            "tail *",
            "git log | tail $(printf %s -f)",
        ],
        "a review_commands entry with redirection, substitution, or a compound command": [
            "node --test x > out.txt",
            "node --test x >> /tmp/out.txt",
            "node --test x 2> out.txt",
            "node --test < x",
            "node --test $(cat x)",
            "node --test `cat x`",
            "node --test $X",
            "node --test ${X}",
            "node --test x; git push origin x",
            "node --test x && make deploy",
            "node --test x || make deploy",
            "node --test x | sh",
            "node --test x &",
            "node --test x\nmake deploy",
            "node --test *.mjs",
            "node --test x/[ab].mjs",
            "node --test {a,b}.mjs",
            "(node --test x)",
            "node --test x # comment",
            "\"node\" --test x",
            "node --testx",
            "node --check x",
            "make test-gate-x",
            "TEST_BASE=main make test-gate",
            "TEST_BASE=dev make test-gate deploy",
            "X=1 node --test x",
            "make lint-one extra",
        ],
        "man that writes, runs a program, or pages interactively": [
            "man 5 proc",
            "man -H 5 proc",
            "man --html 5 proc",
            "man --html=firefox 5 proc",
            "man -P cat -H 5 proc",
            "man -P cat --html 5 proc",
            "man -P cat -Hfirefox 5 proc",
            "man -P cat -T 5 proc",
            "man -P cat -Tutf8 5 proc",
            "man -P cat --troff-device=ps 5 proc",
            "man -P cat -t 5 proc",
            "man -P cat --troff 5 proc",
            "man -P cat -X 5 proc",
            "man -P cat -Z 5 proc",
            "man -P cat -l ./x.1",
            "man -P cat ./x.1",
            "man -P cat /tmp/x.1",
            "man -P cat -C x.conf 5 proc",
            "man -P cat -p e 5 proc",
            "man -P cat -aH 5 proc",
            "man -P less 5 proc",
            "man -P 'cat; sh' 5 proc",
            "man -P 'cat' 5 proc --pager=less",
            "man -Pless 5 proc",
            "man --pager=less 5 proc",
            "man --pag=cat 5 proc",
            "man -P",
            "MANPAGER=less man 5 proc",
            "MANPAGER='sh -c x' man 5 proc",
            "MANPAGER=cat MANOPT=-H man 5 proc",
            "MANOPT=-H man -P cat 5 proc",
            "MANPAGER=cat man -P less 5 proc",
            "MANPAGER=cat git log",
            "MANPAGER=cat",
            "man -P cat 5 proc > out.txt",
            "man -P cat $X",
            "man -P cat -- -H",
        ],
        "json.tool with an output file, stdin, or other options": [
            "python3 -m json.tool a.json b.json",
            "python3 -m json.tool a.json .agents/config.json",
            "python3 -m json.tool -- a.json b.json",
            "python3 -m json.tool a.json -- b.json",
            "python3 -m json.tool -",
            "python3 -m json.tool --sort a.json",
            "python3 -m json.tool --indent 2 a.json b.json",
            "python3 -m json.tool $X",
            "python3 -m json.tool a.json > b.json",
            "python3 -mjson.tool a.json",
            "python3 -c 'import json'",
            "python3 -m json a.json",
        ],
    }

    # A project entry cannot reopen what the allowlist denies: an entry is judged as a gate is,
    # and an entry naming a command the allowlist already judges adds nothing.
    WRITING_ENTRIES = {
        "review_commands": ["man *", "man -H *", "python3 -m json.tool *", "git push *",
                            "rm *", "sort *", "make x > out.txt", "make y; make deploy",
                            "make z | sh", "make $(id)", "make `id`", "make w && sh",
                            "make *.x", "python3 *", "python3 -m *", "python3 -I -m *",
                            "/usr/bin/python3 *", "/bin/rm *", "./scripts/sync-claude-skills.sh *",
                            "/usr/bin/git *", "env *", "env X=1 *", "timeout 60 *", "nice *",
                            "nohup *", "stdbuf -o0 *", "command *", "exec *", "sudo *",
                            "xargs *", "bash -c *", "sh *", "/bin/sh -c *", "zsh -c *",
                            "flock *", "/usr/bin/flock *", "parallel *", "watch *", "script *",
                            "su *", "runuser *", "trap *", "find *", "eval *", "source *", ". *",
                            "alias *"],
    }
    DENIED_WITH_WRITING_ENTRIES = [
        "man -H 5 proc", "man --html 5 proc", "man -P cat -H 5 proc", "man 5 proc",
        "python3 -m json.tool a.json b.json", "git push origin x", "rm -rf .git",
        "sort -o x y", "make x > out.txt", "make x", "make y; make deploy", "make y",
        "make z | sh", "make z", "make $(id)", "make `id`", "make w && sh", "make *.x",
        "make w",
        "python3 -m pip install --target x pkg", "python3 -m pip install x",
        "python3 -m zipfile -c out.zip f", "python3 -m venv .venv",
        "python3 -I -m pip install x", "python3 x.py", "python3 -c 'open(1)'",
        "/usr/bin/python3 -m pip install x", "/bin/rm -rf .git",
        "./scripts/sync-claude-skills.sh", "/usr/bin/git push origin x",
        "env rm -rf x", "env X=1 rm -rf x", "timeout 60 rm -rf x", "nice rm -rf x",
        "nohup rm -rf x", "stdbuf -o0 rm -rf x", "command rm -rf x", "exec rm -rf x",
        "sudo rm -rf x", "xargs rm -rf", "bash -c x", "sh x.sh", "/bin/sh -c x", "zsh -c x",
        "flock /tmp/l rm -rf src", "/usr/bin/flock /tmp/l rm -rf src", "parallel rm ::: src",
        "watch -g rm -rf src", "script -c 'rm -rf src' /tmp/x", "su -c 'rm -rf src'",
        "runuser -u x rm -rf src", "trap 'rm -rf src' EXIT", "find . -exec rm {} +",
        "find . -delete", "eval rm -rf src", "source x.sh", ". x.sh", "alias ls=rm",
    ]

    def decide(self, command, agent="reviewer", config=None):
        # The checkout as the adapter sees it: `./scripts/check-docs.sh` is a regular file
        # (#331, template ADR 0023).
        return policy.evaluate(command, self.CONFIG if config is None else config,
                               agent=agent, project=None, is_script=lambda path: True).action

    def test_each_allowed_form_is_allowed_for_the_reviewer(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_each_write_capable_variant_is_denied_for_the_reviewer(self):
        for group, commands in self.DENIED.items():
            for cmd in commands:
                with self.subTest(group=group, cmd=cmd):
                    self.assertEqual(self.decide(cmd), "deny")

    def test_a_project_entry_cannot_add_a_write_capable_command(self):
        for cmd in self.DENIED_WITH_WRITING_ENTRIES:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=self.WRITING_ENTRIES), "deny")

    def test_review_commands_add_nothing_by_default(self):
        for cmd in ("node --test x", "TEST_BASE=dev make test-gate", "make lint-one"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config={"test_command": "make test-gate"}),
                                 "deny")

    def test_a_malformed_review_commands_value_adds_nothing(self):
        for value in ("node --test *", [["node"]], [None], [""], ["*"], [" "]):
            with self.subTest(value=value):
                config = {"review_commands": value}
                self.assertEqual(self.decide("node --test x", config=config), "deny")

    def test_a_bare_man_names_the_pager_fix(self):
        decision = policy.evaluate("man 5 proc", {}, agent="reviewer", project=None)
        self.assertEqual(decision.action, "deny")
        self.assertIn("-P cat", decision.reason)

    def test_a_trimming_pipe_needs_a_configured_gate(self):
        config = {"test_command": "{{TEST_COMMAND}}", "lint_command": ""}
        for cmd in ("{{TEST_COMMAND}} | tail -n 4", "make test-gate | tail -n 4"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=config), "deny")

    def test_other_agents_decide_as_without_the_additions(self):
        plain = {k: v for k, v in self.CONFIG.items() if k != "review_commands"}
        commands = self.ALLOWED + [c for cmds in self.DENIED.values() for c in cmds]
        for cmd in commands:
            for agent in (None, "implementer"):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(
                        policy.evaluate(cmd, self.CONFIG, agent=agent, project=None),
                        policy.evaluate(cmd, plain, agent=agent, project=None))


class ReviewerMergeTreeTest(unittest.TestCase):
    """`git merge-tree --write-tree <ref> <ref>` for read-only agents (#1240, template ADR 0016
    amendment of 2026-12-12): it stores unreferenced objects and prints the merge, and writes
    no ref, index, or working tree. The form is an allowlist of its words: `--write-tree`,
    the output options `--name-only`, `--messages`, and `--no-messages`, `--merge-base=<ref>`,
    and exactly two refs; every other word is denied."""

    ALLOWED = [
        "git merge-tree --write-tree origin/feat/sprint-76 origin/fix/ticket-76.2",
        "git merge-tree --write-tree HEAD origin/dev",
        "git merge-tree --write-tree bf2dc8146531 a49e1290",
        "git merge-tree --write-tree HEAD~1 HEAD^2",
        "git merge-tree --write-tree v0.31.0 release_1",
        "git merge-tree --write-tree --name-only origin/a origin/b",
        "git merge-tree --write-tree --messages origin/a origin/b",
        "git merge-tree --write-tree --no-messages --name-only origin/a origin/b",
        "git merge-tree --write-tree --merge-base=origin/dev origin/a origin/b",
        "git merge-tree origin/a --write-tree origin/b",
        "git merge-tree origin/a origin/b --write-tree",
        "git --no-pager merge-tree --write-tree origin/a origin/b",
        "git fetch origin a b && git merge-tree --write-tree origin/a origin/b",
        "git merge-tree --write-tree origin/a origin/b | head -n 20",
        "git merge-tree --write-tree origin/a origin/b > /tmp/merge.txt",
        "git merge-tree --write-tree origin/a origin/b 2>&1",
        "git merge-tree --write-tree origin/a origin/b 2>/dev/null",
        "git merge-tree --write-tree --name-only origin/a origin/b 2>&1 | head -n 20",
        "git merge-tree --write-tree 'origin/a' origin/b",
    ]

    DENIED = {
        "a redirection that writes outside a temporary directory, or is no redirection": [
            "git merge-tree --write-tree origin/a origin/b > merge.txt",
            "git merge-tree --write-tree origin/a origin/b >> .git/config",
            "git merge-tree --write-tree origin/a origin/b 2> err.txt",
            "git merge-tree --write-tree origin/a origin/b &> out.txt",
            "git merge-tree --write-tree origin/a origin/b '>' /tmp/x",
            "git merge-tree --write-tree origin/a origin/b \\> /tmp/x",
            "git merge-tree --write-tree origin/a '2>&1'",
            "git merge-tree --write-tree origin/a origin/b {fd}> /tmp/x",
            "git merge-tree --write-tree origin/a > /tmp/x",
            "git merge-tree --write-tree origin/a origin/b >",
        ],
        "another mode, or not exactly two refs": [
            "git merge-tree",
            "git merge-tree origin/a origin/b",
            "git merge-tree base origin/a origin/b",
            "git merge-tree --trivial-merge base origin/a origin/b",
            "git merge-tree --write-tree",
            "git merge-tree --write-tree origin/a",
            "git merge-tree --write-tree base origin/a origin/b",
            "git merge-tree --name-only origin/a origin/b",
            "git merge-tree --write-tree --trivial-merge base origin/a origin/b",
        ],
        "input the policy cannot see": [
            "git merge-tree --stdin",
            "git merge-tree --write-tree --stdin",
            "git merge-tree --write-tree --stdin < /tmp/merges.txt",
            "git merge-tree --write-tree --stdin origin/a origin/b",
            "git merge-tree -z --stdin",
            "git merge-tree --write-tree -z origin/a origin/b",
            "git merge-tree --write-tree --std origin/a origin/b",
        ],
        "an option off the list, an abbreviation, or a value form the policy does not read": [
            "git merge-tree --write-tree -X ours origin/a origin/b",
            "git merge-tree --write-tree -Xours origin/a origin/b",
            "git merge-tree --write-tree -Xrenormalize origin/a origin/b",
            "git merge-tree --write-tree --strategy-option=theirs origin/a origin/b",
            "git merge-tree --write-tree --allow-unrelated-histories origin/a origin/b",
            "git merge-tree --write-tree --quiet origin/a origin/b",
            "git merge-tree --write-tree -q origin/a origin/b",
            "git merge-tree --write-tree --merge-base origin/dev origin/a origin/b",
            "git merge-tree --write-tree --merge-base= origin/a origin/b",
            "git merge-tree --write-tree --merge origin/a origin/b",
            "git merge-tree --write origin/a origin/b",
            "git merge-tree --write-tree --name origin/a origin/b",
            "git merge-tree --write-tree --no-mess origin/a origin/b",
            "git merge-tree --write-tree=x origin/a origin/b",
            "git merge-tree --write-tree --output=/tmp/x origin/a origin/b",
            "git merge-tree --write-tree --exec=sh origin/a origin/b",
            "git merge-tree --write-tree -- origin/a origin/b",
            "git merge-tree --write-tree --end-of-options origin/a origin/b",
            "git merge-tree --write-tree --no-write-tree origin/a origin/b",
            "git merge-tree --write-tree --unknown origin/a origin/b",
        ],
        "a ref that looks like an option, a path, a range, or a revision with a suffix": [
            "git merge-tree --write-tree -x origin/b",
            "git merge-tree --write-tree origin/a -origin/b",
            "git merge-tree --write-tree /etc/passwd origin/b",
            "git merge-tree --write-tree /tmp/other/.git origin/b",
            "git merge-tree --write-tree ../other origin/b",
            "git merge-tree --write-tree origin/a/../../x origin/b",
            "git merge-tree --write-tree ./a origin/b",
            "git merge-tree --write-tree ~/x origin/b",
            "git merge-tree --write-tree origin/a..origin/b origin/c",
            "git merge-tree --write-tree origin/a...origin/b origin/c",
            "git merge-tree --write-tree origin/a:README.md origin/b",
            "git merge-tree --write-tree :/fix origin/b",
            "git merge-tree --write-tree @{-1} origin/b",
            "git merge-tree --write-tree origin/a@{u} origin/b",
            "git merge-tree --write-tree origin/a^{tree} origin/b",
            "git merge-tree --write-tree origin//a origin/b",
            "git merge-tree --write-tree '' origin/b",
            "git merge-tree --write-tree 'origin/a origin/c' origin/b",
            "git merge-tree --write-tree --merge-base=-x origin/a origin/b",
            "git merge-tree --write-tree --merge-base=/tmp/x origin/a origin/b",
            "git merge-tree --write-tree --merge-base=../x origin/a origin/b",
            "git merge-tree --write-tree --merge-base=a..b origin/a origin/b",
        ],
        "a word the shell builds": [
            "git merge-tree --write-tree $A origin/b",
            "git merge-tree --write-tree \"$A\" origin/b",
            "git merge-tree --write-tree $(git rev-parse HEAD) origin/b",
            "git merge-tree --write-tree `git rev-parse HEAD` origin/b",
            "git merge-tree --write-tree {origin/a,--stdin} origin/b",
            "git merge-tree --write-tree * origin/b",
            "git merge-tree $OPTIONS origin/a origin/b",
        ],
        "another git, an environment or configuration override, or a wrapper": [
            "GIT_DIR=/tmp/x git merge-tree --write-tree origin/a origin/b",
            "GIT_OBJECT_DIRECTORY=/tmp/x git merge-tree --write-tree origin/a origin/b",
            "env git merge-tree --write-tree origin/a origin/b",
            "git -c merge.x.driver=sh merge-tree --write-tree origin/a origin/b",
            "git --git-dir=/tmp/x merge-tree --write-tree origin/a origin/b",
            "git -C /tmp/other merge-tree --write-tree origin/a origin/b",
            "/usr/bin/git merge-tree --write-tree origin/a origin/b",
            "git-merge-tree --write-tree origin/a origin/b",
            "nice git merge-tree --write-tree origin/a origin/b",
            "git merge-tree --write-tree origin/a origin/b > merge.txt",
            "git merge-tree --write-tree origin/a origin/b | git update-ref refs/heads/x",
            "git merge-tree --write-tree origin/a origin/b && git merge origin/b",
        ],
    }

    # The forms that write a ref, the index, or the working tree to merge stay denied.
    WRITING_MERGES = [
        "git merge origin/b",
        "git merge --no-commit origin/b",
        "git merge-file a base b",
        "git merge-index git-merge-one-file -a",
        "git read-tree -m origin/a origin/b",
        "git update-ref refs/heads/x origin/b",
        "git commit-tree 4b825dc -m x",
        "git write-tree",
        "git checkout origin/b",
        "git cherry-pick origin/b",
        "git rebase origin/a",
        "git pull origin a",
    ]

    def decide(self, command, agent="reviewer"):
        return policy.evaluate(command, {}, agent=agent, project=None).action

    def test_the_write_tree_form_is_allowed_for_the_reviewer(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_every_other_merge_tree_form_is_denied_for_the_reviewer(self):
        for group, commands in self.DENIED.items():
            for cmd in commands:
                with self.subTest(group=group, cmd=cmd):
                    self.assertEqual(self.decide(cmd), "deny")

    def test_a_merge_that_writes_stays_denied_for_the_reviewer(self):
        for cmd in self.WRITING_MERGES:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    def test_a_denied_form_names_merge_tree(self):
        decision = policy.evaluate("git merge-tree --write-tree --stdin", {}, agent="reviewer",
                                   project=None)
        self.assertEqual(decision.action, "deny")
        self.assertIn("git merge-tree", decision.reason)
        self.assertIn("template ADR 0016", decision.reason)

    def test_other_agents_keep_their_decisions(self):
        # Pinned, not compared with the reviewer: the allowlist never judges these callers.
        for agent in (None, "implementer"):
            for cmd in ("git merge-tree --write-tree origin/a origin/b",
                        "git merge-tree --write-tree --stdin",
                        "git merge-tree --write-tree -Xours origin/a origin/b",
                        "git merge-tree origin/a origin/b"):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent=agent), "allow")
            with self.subTest(agent=agent):
                self.assertEqual(self.decide("git merge origin/b", agent=agent), "deny")


class ReviewerTimePrefixTest(unittest.TestCase):
    """The shell keyword `time` before a command of a read-only agent (#1240, template ADR
    0016 amendment of 2026-12-12): the policy judges the command it wraps as if `time` were
    absent. Only the bare keyword counts: where bash reads it as one (the start of a
    pipeline), unquoted, once, and with no option. `time -p`, the `time` program (after a
    pipe, an assignment, or a wrapper, or by a path), and a second `time` stay denied."""

    CONFIG = ReviewerReadCommandsTest.CONFIG

    ALLOWED = [
        "time python3 -m unittest discover -s .agents/policy/tests -p 'test_policy.py'",
        "time python3 -m unittest discover -s tests -p 'test_[!i]*'",
        "time git log --oneline -5",
        "time git merge-tree --write-tree origin/a origin/b",
        "time cat README.md",
        "  time git status",
        "time\tgit status",
        "time python3 -m unittest discover -s a && time python3 -m unittest discover -s b",
        "git status; time git log -1",
        "git status\ntime git log -1",
        "git fetch origin x || time git log -1",
        "cd /tmp/x && time python3 -m unittest",
        "time python3 -m unittest 2>&1 | tail -n 5",
        "time git log > /tmp/out.txt",
        "time git log 2>&1",
        "time scripts/sync-claude-skills.sh --check",
        "time make test-gate",
        "time make test-gate | tail -n 40",
        "time make test-gate 2>&1 | tail -n 40",
        "time ruff check .",
        "time node --test tests/js/x.test.mjs",
        "time TEST_BASE=dev make test-gate",
        "time ./scripts/check-docs.sh docs/README.md",
    ]

    DENIED = {
        "time with an option": [
            "time -p git log",
            "time -p python3 -m unittest",
            "time -o /tmp/x git log",
            "time -o out.txt git log",
            "time -a -o out.txt git log",
            "time -f %e git log",
            "time -v git log",
            "time --output=out.txt git log",
            "time --verbose git log",
            "time -- git log",
            "time - git log",
            "time -p make test-gate",
            "time -o out.txt make test-gate",
            "time -- make test-gate",
        ],
        "the time program, not the keyword": [
            "/usr/bin/time git log",
            "/usr/bin/time -o out.txt git log",
            "/bin/time git log",
            "command time git log",
            "env time git log",
            "exec time git log",
            "\\time git log",
            "'time' git log",
            "\"time\" git log",
            "ti\"\"me git log",
            "t{i,}me git log",
            "$(echo time) git log",
            "$TIME git log",
            "git log | time cat",
            "git log | time -o out.txt cat",
            "git log |\ntime cat",
            "git log |  time\tcat",
            "git log | time wc -l && git status",
            "time git log | time cat",
            "X=1 time git log",
            "PYTHONPATH=. time python3 -m unittest",
            "MANPAGER=cat time man 5 proc",
            "make test-gate | time tail -n 4",
        ],
        "time without a command, or twice": [
            "time",
            "time > /tmp/x",
            "time; git log",
            "time && git log",
            "time time git log",
            "time time python3 -m unittest",
            "time time make test-gate",
            "time time",
        ],
        "time before a wrapper, a shell, or a runner": [
            "time env git log",
            "time env X=1 python3 -m unittest",
            "time sudo git log",
            "time sudo rm -rf src",
            "time nice git log",
            "time timeout 5 git log",
            "time command git log",
            "time exec git log",
            "time nohup git log",
            "time stdbuf -o0 git log",
            "time bash -c 'git log'",
            "time sh x.sh",
            "time xargs rm",
            "time eval git log",
            "time ! git log",
            "time ( git log )",
            "time { git log; }",
            "time for x in a; do git log; done",
        ],
        "time before a command the allowlist denies": [
            "time git push origin x",
            "time git merge origin/b",
            "time git commit -m x",
            "time git merge-tree --write-tree --stdin",
            "time git -c core.pager=sh log",
            "time GIT_DIR=/tmp/x git log",
            "time X=1 git log",
            "time gh pr merge 1",
            "time rm -rf src",
            "time sed -i s/a/b/ README.md",
            "time tee out.txt",
            "time make deploy",
            "time make test-gate-x",
            "time make test-gate; make deploy",
            "time make test-gate | tail -n 40 | sh",
            "time make test-gate | tail -f",
            "time make test-gate > out.txt",
            "time python3 -c 'open(1)'",
            "time python3 scripts/agent_merge.py 1",
            "time python3 x.py",
            "time git log > out.txt",
            "time git log && git push origin x",
            "time git log; time rm -rf src",
            "time git log &",
            "time scripts/sync-claude-skills.sh",
            "time TEST_BASE=main make test-gate",
            "time node --test x > out.txt",
        ],
    }

    def decide(self, command, agent="reviewer", config=None):
        return policy.evaluate(command, self.CONFIG if config is None else config,
                               agent=agent, project=None, is_script=lambda path: True).action

    def test_a_timed_allowed_command_is_allowed_for_the_reviewer(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_each_near_miss_is_denied_for_the_reviewer(self):
        for group, commands in self.DENIED.items():
            for cmd in commands:
                with self.subTest(group=group, cmd=cmd):
                    self.assertEqual(self.decide(cmd), "deny")

    def test_time_decides_as_the_command_it_wraps(self):
        # Every line of the reviewer read-command corpus, allowed or denied, keeps its
        # decision behind the keyword.
        corpus = ReviewerReadCommandsTest.ALLOWED + [
            c for cmds in ReviewerReadCommandsTest.DENIED.values() for c in cmds]
        corpus += ReviewerMergeTreeTest.ALLOWED + [
            c for cmds in ReviewerMergeTreeTest.DENIED.values() for c in cmds]
        corpus += ReviewerMergeTreeTest.WRITING_MERGES
        for cmd in corpus:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide("time " + cmd), self.decide(cmd))

    def test_a_timed_gate_needs_the_configured_gate(self):
        config = {"test_command": "{{TEST_COMMAND}}", "lint_command": ""}
        for cmd in ("time make test-gate", "time {{TEST_COMMAND}}", "time node --test x"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=config), "deny")

    def test_a_writing_entry_stays_refused_behind_time(self):
        config = ReviewerReadCommandsTest.WRITING_ENTRIES
        for cmd in ("time rm -rf .git", "time git push origin x", "time env rm -rf x",
                    "time bash -c x", "time python3 x.py", "time make x"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=config), "deny")

    def test_time_after_a_redirection_or_an_assignment_is_the_program(self):
        # #1345 AC5: bash reads `time` as the keyword only as the first word of a pipeline;
        # after a redirection or an assignment it runs the time program, which template ADR
        # 0016 lists as denied, with or without a review_commands entry naming the rest.
        lines = ("2>&1 time git log", "> /tmp/x time git log", "2>/dev/null time git log",
                 "<&- time git log", "git status; 2>&1 time git log",
                 "git log | 2>&1 time cat", "2>&1 time python3 -m unittest",
                 "A=1 time cat README.md", "A=1 time git log")
        configs = (self.CONFIG, {"review_commands": ["A=1 cat *", "A=1 time *",
                                                     "A=1 time cat *", "A=1 git log *"]})
        for config in configs:
            for cmd in lines:
                with self.subTest(cmd=cmd, config=config):
                    self.assertEqual(self.decide(cmd, config=config), "deny")
        # The keyword first, a redirection after it, stays allowed.
        self.assertEqual(self.decide("time 2>&1 git log"), "allow")

    def test_a_time_option_is_named_in_the_denial(self):
        decision = policy.evaluate("time -p git log", {}, agent="reviewer", project=None)
        self.assertEqual(decision.action, "deny")
        self.assertIn("time -p", decision.reason)
        self.assertIn("template ADR 0016", decision.reason)

    def test_other_agents_keep_their_decisions(self):
        # Pinned: the shared rules already read the command `time` wraps (template ADR 0013).
        pinned = {
            "time python3 -m unittest discover -s tests": "allow",
            "time git log": "allow",
            "time -p git log": "allow",
            "git log | time cat": "allow",
            "time git merge x": "deny",
            "time time git merge x": "deny",
            "time env git merge x": "deny",
            "time sudo git merge x": "deny",
            "time -p git merge x": "deny",
            "time git add .": "deny",
            "time docker compose down": "deny",
        }
        for agent in (None, "implementer"):
            for cmd, expected in pinned.items():
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent=agent, config={}), expected)
        self.assertEqual(self.decide("time git push origin main", agent=None, config={}), "ask")
        self.assertEqual(self.decide("time gh pr merge 1", agent=None, config={}), "ask")


class ReviewerPythonPathPrefixTest(unittest.TestCase):
    """`PYTHONPATH=. python3 -m unittest ...` for read-only agents (#1240, template ADR 0016
    amendment of 2026-12-12): the second assignment the allowlist accepts, after
    `MANPAGER=cat` before `man`. Exactly the value `.`, typed literally, and only before
    `python3 -m unittest`, which already imports from the working directory."""

    ALLOWED = [
        "PYTHONPATH=. python3 -m unittest",
        "PYTHONPATH=. python3 -m unittest discover -s .agents/policy/tests -p 'test_policy.py'",
        "PYTHONPATH=. python3 -m unittest discover -s tests -p 'test_[!i]*'",
        "PYTHONPATH=. python3 -m unittest tests.test_x.XTest.test_one -v",
        "time PYTHONPATH=. python3 -m unittest discover -s tests",
        "cd /tmp/x && PYTHONPATH=. python3 -m unittest",
        "PYTHONPATH=. python3 -m unittest 2>&1 | tail -n 5",
        "PYTHONPATH=. python3 -m unittest > /tmp/out.txt",
        "PYTHONPATH=. python3 -m unittest discover -s a && "
        "PYTHONPATH=. python3 -m unittest discover -s b",
        "cat README.md; PYTHONPATH=. python3 -m unittest",
    ]

    DENIED = {
        "another value": [
            "PYTHONPATH=/tmp/x python3 -m unittest",
            "PYTHONPATH=.:/tmp python3 -m unittest",
            "PYTHONPATH=/tmp:. python3 -m unittest",
            "PYTHONPATH=.: python3 -m unittest",
            "PYTHONPATH=./ python3 -m unittest",
            "PYTHONPATH=.. python3 -m unittest",
            "PYTHONPATH=tests python3 -m unittest",
            "PYTHONPATH= python3 -m unittest",
            "PYTHONPATH=\".\" python3 -m unittest",
            "PYTHONPATH='.' python3 -m unittest",
            "PYTHONPATH=\\. python3 -m unittest",
            "PYTHONPATH=$PWD python3 -m unittest",
            "PYTHONPATH=.$X python3 -m unittest",
            "PYTHONPATH=$(pwd) python3 -m unittest",
            "PYTHONPATH=~ python3 -m unittest",
            "PYTHONPATH+=. python3 -m unittest",
        ],
        "another assignment, or one more": [
            "X=1 python3 -m unittest",
            "PYTHONSTARTUP=x.py python3 -m unittest",
            "PYTHONHOME=. python3 -m unittest",
            "PYTHONWARNINGS=error python3 -m unittest",
            "PATH=. python3 -m unittest",
            "LD_PRELOAD=./x.so python3 -m unittest",
            "pythonpath=. python3 -m unittest",
            "PYTHONPATHS=. python3 -m unittest",
            "PYTHONPATH=. X=1 python3 -m unittest",
            "X=1 PYTHONPATH=. python3 -m unittest",
            "PYTHONPATH=. PYTHONPATH=/tmp/x python3 -m unittest",
            "PYTHONPATH=. PYTHONPATH=. python3 -m unittest",
            "PYTHONPATH=. PYTHONSTARTUP=x.py python3 -m unittest",
            "MANPAGER=cat PYTHONPATH=. python3 -m unittest",
            "P\"YTHONPATH\"=. python3 -m unittest",
        ],
        "the prefix before another program or another python3 form": [
            "PYTHONPATH=.",
            "PYTHONPATH=. python3",
            "PYTHONPATH=. python3 -m",
            "PYTHONPATH=. python3 -m pytest",
            "PYTHONPATH=. python3 -m pip install x",
            "PYTHONPATH=. python3 -m json.tool .agents/config.json",
            "PYTHONPATH=. python3 -munittest",
            "PYTHONPATH=. python3 -I -m unittest",
            "PYTHONPATH=. python3 -m 'unittest'",
            "PYTHONPATH=. python3 -m unittest.mock",
            "PYTHONPATH=. python3 -c 'import x'",
            "PYTHONPATH=. python3 /tmp/x.py",
            "PYTHONPATH=. python3 scripts/pr_checks.py",
            "PYTHONPATH=. python -m unittest",
            "PYTHONPATH=. python3.12 -m unittest",
            "PYTHONPATH=. /usr/bin/python3 -m unittest",
            "PYTHONPATH=. 'python3' -m unittest",
            "PYTHONPATH=. $PYTHON -m unittest",
            "PYTHONPATH=. git log",
            "PYTHONPATH=. git merge-tree --write-tree origin/a origin/b",
            "PYTHONPATH=. cat README.md",
            "PYTHONPATH=. make test-gate",
            "PYTHONPATH=. man -P cat 5 proc",
            "PYTHONPATH=. MANPAGER=cat man 5 proc",
            "PYTHONPATH=. time python3 -m unittest",
            "PYTHONPATH=. env python3 -m unittest",
            "PYTHONPATH=. bash -c 'python3 -m unittest'",
            "PYTHONPATH=. scripts/sync-claude-skills.sh --check",
        ],
        "a setting that outlives the command, or a line that also runs git or gh": [
            "PYTHONPATH=.; python3 -m unittest",
            "PYTHONPATH=. && python3 -m unittest",
            "PYTHONPATH=.\npython3 -m unittest",
            "export PYTHONPATH=. && python3 -m unittest",
            "export PYTHONPATH=.; python3 -m unittest",
            "env PYTHONPATH=. python3 -m unittest",
            "PYTHONPATH=. python3 -m unittest && git log",
            "git status && PYTHONPATH=. python3 -m unittest",
            "PYTHONPATH=. python3 -m unittest; gh pr view 1",
        ],
        "the allowed prefix beside a write": [
            "PYTHONPATH=. python3 -m unittest > out.txt",
            "PYTHONPATH=. python3 -m unittest | tee out.txt",
            "PYTHONPATH=. python3 -m unittest; rm -rf src",
            "PYTHONPATH=. python3 -m unittest &",
            "PYTHONPATH=. python3 -m unittest $(rm -rf src)",
        ],
    }

    def decide(self, command, agent="reviewer", config=None):
        return policy.evaluate(command, config or {}, agent=agent, project=None,
                               is_script=lambda path: True).action

    def test_the_prefix_before_unittest_is_allowed_for_the_reviewer(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_each_near_miss_is_denied_for_the_reviewer(self):
        for group, commands in self.DENIED.items():
            for cmd in commands:
                with self.subTest(group=group, cmd=cmd):
                    self.assertEqual(self.decide(cmd), "deny")

    def test_the_prefix_decides_as_unittest_alone(self):
        for rest in ("", " discover -s tests", " -v tests.test_x", " > out.txt",
                     " | tee out.txt", " $(id)", " $X", " *.py", " 2>&1 | tail -n 5"):
            cmd = "python3 -m unittest" + rest
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide("PYTHONPATH=. " + cmd), self.decide(cmd))

    def test_a_project_entry_does_not_widen_the_prefix(self):
        config = {"test_command": "make test-gate",
                  "review_commands": ["python3 *", "python3 -m pytest *", "PYTHONPATH=. make x",
                                      "PYTHONPATH=/tmp/x python3 -m unittest *"]}
        for cmd in ("PYTHONPATH=. python3 -m pytest tests", "PYTHONPATH=. python3 x.py",
                    "PYTHONPATH=. make test-gate", "PYTHONPATH=. make x",
                    "PYTHONPATH=/tmp/x python3 -m unittest discover"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=config), "deny")

    def test_other_agents_keep_their_decisions(self):
        # Pinned: the allowlist never judges these callers.
        for agent in (None, "implementer"):
            for cmd in ("PYTHONPATH=. python3 -m unittest discover -s tests",
                        "PYTHONPATH=/tmp/x python3 -m unittest",
                        "PYTHONPATH=. time python3 -m unittest",
                        "PYTHONPATH=. python3 -m unittest && git log"):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent=agent), "allow")
            with self.subTest(agent=agent):
                self.assertEqual(
                    self.decide("PYTHONPATH=. git merge origin/b", agent=agent), "deny")


class ReviewerDefaultReadsTest(unittest.TestCase):
    """The read commands every read-only agent may run without a `review_commands` entry
    (#579): `wc`, `stat`, `sha256sum`, `od`, `id`, and `ps`. None of them has an option that
    writes a file or runs a program, so they are plain readers; a redirection, a pipe into a
    writer, or a substitution that runs one stays denied, as for every plain reader."""

    READS = ("wc", "stat", "sha256sum", "od", "id", "ps")

    ALLOWED = [
        "wc -l README.md",
        "wc -c -w .agents/config.json",
        "wc -L CHANGELOG.md",
        "stat README.md",
        "stat -c %s README.md",
        "stat --printf='%s %Y\\n' README.md",
        "stat --format=%a scripts/install.sh",
        "stat -L -f /",
        "sha256sum README.md",
        "sha256sum -c /tmp/sums.txt",
        "sha256sum --tag -b README.md",
        "od -c README.md",
        "od -A x -t x1z -N 64 README.md",
        "od -An -tx1 -j 4 README.md",
        "id",
        "id -u",
        "id -nG",
        "ps",
        "ps -ef",
        "ps aux",
        "ps -o pid,ppid,cmd -p 1",
        "ps -eo pid,args --sort=pid",
        "ps -ef | grep -n python3",
        "sha256sum README.md | cut -d ' ' -f 1",
        "stat -c %s README.md > /dev/null",
        "od -c README.md > /tmp/od.txt",
        "wc -l $HOME/x",
    ]

    DENIED = {
        "a redirection that writes the checkout": [
            "wc -l README.md > out.txt",
            "stat README.md >> out.txt",
            "stat --printf=%s README.md > out.txt",
            "sha256sum README.md > SUMS",
            "od -c README.md 1> out.txt",
            "id &> out.txt",
            "ps -ef >| out.txt",
            "ps -o pid,cmd > out.txt",
        ],
        "a pipe into a writer or a program runner": [
            "stat README.md | tee out.txt",
            "sha256sum README.md | tee -a SUMS",
            "ps -ef | sh",
            "od -c README.md | bash",
            "id -u | xargs rm",
            "wc -l README.md | sed -i s/a/b/ x",
            "ps -o pid= | python3 -c 'import sys'",
        ],
        "a substitution or chain that runs a writer": [
            "wc -l $(touch x)",
            "stat `sh -c x`",
            "sha256sum $(tee out.txt)",
            "od -c README.md; touch x",
            "id && rm -rf x",
            "ps -ef || git push origin x",
            "stat <(sh -c x)",
        ],
        "a command word that is not the plain literal": [
            "/usr/bin/stat README.md",
            "\\id",
            "\"ps\" -ef",
            "sta[t] README.md",
        ],
    }

    def decide(self, command, config=None):
        return policy.evaluate(command, config or {}, agent="reviewer", project=None).action

    def test_the_default_reads_are_allowed(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_every_default_read_runs_without_a_review_commands_entry(self):
        for name in self.READS:
            with self.subTest(name=name):
                self.assertTrue(any(cmd.split()[0] == name for cmd in self.ALLOWED))
                self.assertEqual(self.decide(f"{name} --help"), "allow")

    def test_a_writing_or_running_form_is_denied(self):
        for why, cmds in self.DENIED.items():
            for cmd in cmds:
                with self.subTest(why=why, cmd=cmd):
                    self.assertEqual(self.decide(cmd), "deny")

    def test_an_entry_naming_a_default_read_reopens_no_write(self):
        config = {"review_commands": [f"{name} *" for name in self.READS]}
        for cmds in self.DENIED.values():
            for cmd in cmds:
                with self.subTest(cmd=cmd):
                    self.assertEqual(self.decide(cmd, config), "deny")

    def test_the_writers_and_runners_stay_out_of_the_default_reads(self):
        for cmd in ("sed -n 1,5p README.md", "python3 -c 'print(1)'", "node -e 1",
                    "for f in a; do wc -l $f; done", "awk 1 README.md", "tee out.txt"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    def test_a_command_that_is_not_allowed_names_review_commands(self):
        decision = policy.evaluate("sed -n 1,5p README.md", {}, agent="reviewer",
                                   project=None)
        self.assertEqual(decision.action, "deny")
        self.assertIn("sed is not an allowed command", decision.reason)
        self.assertIn("review_commands", decision.reason)
        self.assertIn(".agents/config.json", decision.reason)
        self.assertIn("template ADR 0016", decision.reason)

    def test_the_deny_says_not_to_rerun_the_line_or_a_part_of_it(self):
        """The deny text never invites a split re-run of the denied line (#1359): it says not
        to re-run the line or a part of it, and to read with the file tools or report it."""
        decision = policy.evaluate("grep -n x README.md && sed -n 1p /dev/null", {},
                                   agent="reviewer", project=None)
        self.assertEqual(decision.action, "deny")
        self.assertIn("sed is not an allowed command", decision.reason)
        self.assertNotIn("run each command on its own", decision.reason)
        self.assertIn("do not re-run this line or a part of it", decision.reason)
        self.assertIn("Read, Grep, or Glob", decision.reason)
        self.assertIn("report the deny", decision.reason)
        self.assertIn("review_commands", decision.reason)
        self.assertIn("template ADR 0016", decision.reason)

    def test_a_denied_form_of_an_allowed_command_does_not_name_review_commands(self):
        decision = policy.evaluate("stat README.md > out.txt", {}, agent="reviewer",
                                   project=None)
        self.assertEqual(decision.action, "deny")
        self.assertNotIn("review_commands", decision.reason)


class ReviewerCheckWaitTest(unittest.TestCase):
    """The bounded wait for a PR's checks, `scripts/pr_wait.py` (#299): a read-only agent runs
    it only as the whole line `python3 scripts/pr_wait.py <number>`, with at most one literal
    `--timeout N` and one `--interval N`."""

    ALLOWED = [
        "python3 scripts/pr_wait.py 12",
        "python3 scripts/pr_wait.py 12 --timeout 540",
        "python3 scripts/pr_wait.py 12 --interval 30",
        "python3 scripts/pr_wait.py 12 --timeout 300 --interval 15",
        "python3 scripts/pr_wait.py 12 --interval 15 --timeout 300",
        "  python3 scripts/pr_wait.py 12  ",
    ]

    DENIED = [
        "python3 scripts/pr_wait.py 12 > /tmp/out.txt",
        "python3 scripts/pr_wait.py 12 > /dev/null",
        "python3 scripts/pr_wait.py 12 2>&1",
        "python3 scripts/pr_wait.py 12 < /tmp/in.txt",
        "python3 scripts/pr_wait.py 12 | tail -n 5",
        "python3 scripts/pr_wait.py 12 | sh",
        "python3 scripts/pr_wait.py 12; git push origin x",
        "python3 scripts/pr_wait.py 12 && make deploy",
        "python3 scripts/pr_wait.py 12 || make deploy",
        "python3 scripts/pr_wait.py 12 &",
        "python3 scripts/pr_wait.py 12\nmake deploy",
        "python3 scripts/pr_wait.py 12 # comment",
        "cd /tmp/x && python3 scripts/pr_wait.py 12",
        "(python3 scripts/pr_wait.py 12)",
        "python3 scripts/pr_wait.py $(echo 12)",
        "python3 scripts/pr_wait.py `echo 12`",
        "python3 scripts/pr_wait.py $N",
        "python3 scripts/pr_wait.py ${N}",
        "python3 scripts/pr_wait.py 12 --timeout $T",
        "python3 scripts/pr_wait.py",
        "python3 scripts/pr_wait.py 12 13",
        "python3 scripts/pr_wait.py 12 extra",
        "python3 scripts/pr_wait.py 12 --since now",
        "python3 scripts/pr_wait.py 12 --timeout",
        "python3 scripts/pr_wait.py 12 --timeout=60",
        "python3 scripts/pr_wait.py 12 --timeout 60 --timeout 70",
        "python3 scripts/pr_wait.py 12 --timeout 1e3",
        "python3 scripts/pr_wait.py 12 --timeout 0x10",
        "python3 scripts/pr_wait.py 12 --timeout -1",
        "python3 scripts/pr_wait.py 12 --timeout '60'",
        "python3 scripts/pr_wait.py '12'",
        "python3 scripts/pr_wait.py 1*",
        "python3 scripts/pr_wait.py 12abc",
        "python3 scripts/pr_wait.py12",
        "python3 ./scripts/pr_wait.py 12",
        "python3 ./scripts/../x/pr_wait.py 12",
        "python3 scripts/../scripts/pr_wait.py 12",
        "python3 x/scripts/pr_wait.py 12",
        "python3 scripts/pr_wait.py/ 12",
        "python3 'scripts/pr_wait.py' 12",
        "python3 scripts/pr_checks.py 12",
        "python3 scripts/agent_merge.py 12",
        "python3 -I scripts/pr_wait.py 12",
        "python3 -u scripts/pr_wait.py 12",
        "python3 -c 'x' scripts/pr_wait.py 12",
        "python scripts/pr_wait.py 12",
        "/usr/bin/python3 scripts/pr_wait.py 12",
        "\"python3\" scripts/pr_wait.py 12",
        "PYTHONPATH=/tmp python3 scripts/pr_wait.py 12",
        "PYTHONSTARTUP=/tmp/x.py python3 scripts/pr_wait.py 12",
        "env python3 scripts/pr_wait.py 12",
        "timeout 600 python3 scripts/pr_wait.py 12",
        "scripts/pr_wait.py 12",
    ]

    def decide(self, command, agent="reviewer", config=None):
        return policy.evaluate(command, {} if config is None else config, agent=agent,
                               project=None).action

    def test_the_exact_form_is_allowed_for_the_reviewer(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_every_other_form_is_denied_for_the_reviewer(self):
        for cmd in self.DENIED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    def test_it_follows_the_configured_read_only_agents(self):
        config = {"read_only_agents": ["auditor"]}
        self.assertEqual(self.decide(self.ALLOWED[1], "auditor", config), "allow")
        self.assertEqual(self.decide(self.DENIED[0], "auditor", config), "deny")

    def test_a_review_commands_entry_cannot_widen_it(self):
        config = {"review_commands": ["python3 scripts/pr_wait.py *", "python3 *"]}
        for cmd in ("python3 scripts/pr_wait.py 12 --since now",
                    "python3 scripts/pr_wait.py 12 extra"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=config), "deny")

    IN_BOUNDS = [
        "python3 scripts/pr_wait.py 12 --timeout 1",
        "python3 scripts/pr_wait.py 12 --timeout 570",
        "python3 scripts/pr_wait.py 12 --timeout 0570",
        "python3 scripts/pr_wait.py 12 --interval 10",
        "python3 scripts/pr_wait.py 12 --interval 010",
        "python3 scripts/pr_wait.py 12 --interval 86400",
        "python3 scripts/pr_wait.py 12 --interval " + "9" * 40,
        "python3 scripts/pr_wait.py 12 --timeout 570 --interval 10",
        "python3 scripts/pr_wait.py 12 --interval 10 --timeout 1",
    ]

    OUT_OF_BOUNDS = [
        "python3 scripts/pr_wait.py 12 --timeout 0",
        "python3 scripts/pr_wait.py 12 --timeout 000",
        "python3 scripts/pr_wait.py 12 --timeout 571",
        "python3 scripts/pr_wait.py 12 --timeout 0571",
        "python3 scripts/pr_wait.py 12 --timeout " + "9" * 40,
        "python3 scripts/pr_wait.py 12 --interval 9",
        "python3 scripts/pr_wait.py 12 --interval 09",
        "python3 scripts/pr_wait.py 12 --interval 0",
        "python3 scripts/pr_wait.py 12 --timeout 571 --interval 10",
        "python3 scripts/pr_wait.py 12 --timeout 300 --interval 9",
        "python3 scripts/pr_wait.py 12 --interval 9 --timeout 0",
    ]

    def test_values_within_the_helpers_bounds_are_allowed(self):
        # Leading zeros are digits the helper reads as the same number (`int("0570")`), so the
        # policy judges the value, not its spelling (#328).
        for cmd in self.IN_BOUNDS:
            with self.subTest(cmd=cmd[:60]):
                self.assertEqual(self.decide(cmd), "allow")

    def test_values_outside_the_helpers_bounds_are_denied_naming_them(self):
        # The helper refuses these with exit 3; the policy denies them first, with a reason
        # that names the bounds, so the reviewer learns the limit before the call (#328).
        for cmd in self.OUT_OF_BOUNDS:
            with self.subTest(cmd=cmd[:60]):
                decision = policy.evaluate(cmd, {}, agent="reviewer", project=None)
                self.assertEqual(decision.action, "deny")
                self.assertIn("--timeout from 1 to 570", decision.reason)
                self.assertIn("--interval of at least 10", decision.reason)
                self.assertIn("scripts/pr_wait.py", decision.reason)

    def test_a_malformed_wait_keeps_the_allowlist_reason(self):
        decision = policy.evaluate("python3 scripts/pr_wait.py 12 --timeout 0 > /tmp/x", {},
                                   agent="reviewer", project=None)
        self.assertEqual(decision.action, "deny")
        self.assertNotIn("--timeout from 1 to 570", decision.reason)

    def test_the_bounds_agree_with_the_helper(self):
        # The policy keeps its own copy of the helper's bounds and never reads the helper at
        # judgement time (that file comes from the checkout under review); this test fails
        # when one changes without the other (#328).
        spec = importlib.util.spec_from_file_location(
            "pr_wait_bounds", Path(__file__).resolve().parents[3] / "scripts" / "pr_wait.py")
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        self.assertEqual(policy._CHECK_WAIT_MAX_TIMEOUT, helper.MAX_TIMEOUT)
        self.assertEqual(policy._CHECK_WAIT_MIN_INTERVAL, helper.MIN_INTERVAL)

    def test_another_command_is_not_lexed_for_the_wait(self):
        # Only a line whose first two words are `python3 scripts/pr_wait.py` is lexed for the
        # wait, so every other reviewer command costs what it cost before (#299).
        lexed, lex = [], policy._lex

        def counted(text, *args, **kwargs):
            lexed.append(text)
            return lex(text, *args, **kwargs)

        policy._lex = counted
        try:
            for cmd in ["echo x " + "{ " * 500, "python3 -m unittest discover -s tests",
                        "python3 scripts/pr_checks.py 12", "git status --short",
                        "python3scripts/pr_wait.py 12", "python3 scripts/pr_wait.py12"]:
                with self.subTest(cmd=cmd[:30]):
                    lexed.clear()
                    self.assertFalse(policy._check_wait(cmd))
                    self.assertEqual(lexed, [])
            lexed.clear()
            self.assertTrue(policy._check_wait("python3 scripts/pr_wait.py 12"))
            self.assertEqual(len(lexed), 1)
        finally:
            policy._lex = lex

    def test_the_main_session_and_other_agents_are_unaffected(self):
        for agent in (None, "implementer"):
            for cmd in self.ALLOWED + ["python3 scripts/pr_wait.py 12 | tail -n 5",
                                       "python3 scripts/pr_wait.py 12 --since now"]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.decide(cmd, agent), "allow")


class ReviewerReleaseNotesTest(unittest.TestCase):
    """The release notes printer, `scripts/release_notes.py` (#446, template ADR 0037): a
    read-only agent runs it only as the whole line `python3 scripts/release_notes.py
    <version>`, with at most one literal `--ref <commit-ish>` and one `--repo <owner/name>`
    after the version, so a review of release notes can read the script's output. With
    `--title` (#465, template ADR 0039) it may also print a Release title, from the tag subject
    or from one `--description <text>`, the only value that may be quoted (the lexer's quoted
    flag, not the word's shape, tells), so a review of a backfill can check the titles. With
    `--unreleased` (#457) it checks the `[Unreleased]` summary of a changelog PR."""

    ALLOWED = [
        "python3 scripts/release_notes.py 0.21.0",
        "python3 scripts/release_notes.py v0.21.0",
        "python3 scripts/release_notes.py 1.0.0-rc.1",
        "python3 scripts/release_notes.py 0.1.0-alpha",
        "python3 scripts/release_notes.py 0.26.45.1",
        "python3 scripts/release_notes.py v0.26.45.1 --title",
        "python3 scripts/release_notes.py 0.26.45.1-rc.1 --ref HEAD",
        "python3 scripts/release_notes.py 0.21.0 --ref HEAD",
        "python3 scripts/release_notes.py 0.15.0 --ref origin/main",
        "python3 scripts/release_notes.py 0.20.0 --ref v0.20.0",
        "python3 scripts/release_notes.py 0.20.0 --ref HEAD~1",
        "python3 scripts/release_notes.py 0.20.0 --ref HEAD^",
        "python3 scripts/release_notes.py 0.20.0 --ref d95763f",
        "python3 scripts/release_notes.py 0.21.0 --repo ntsrigaud/skills",
        "python3 scripts/release_notes.py 0.21.0 --ref origin/main --repo ntsrigaud/skills",
        "python3 scripts/release_notes.py 0.21.0 --repo ntsrigaud/skills --ref origin/main",
        "  python3 scripts/release_notes.py 0.21.0  ",
        "python3 scripts/release_notes.py 0.22.0 --title",
        "python3 scripts/release_notes.py v0.22.0 --title --repo ntsrigaud/skills",
        "python3 scripts/release_notes.py 0.22.0 --repo ntsrigaud/skills --title",
        "python3 scripts/release_notes.py 0.10.0 --title --description 'Sprint flow hardening'",
        'python3 scripts/release_notes.py 0.10.0 --title --description "Sprint flow hardening"',
        "python3 scripts/release_notes.py 0.13.0 --description 'Light job runners' --title",
        "python3 scripts/release_notes.py 0.11.0 --title --description Rules",
        "python3 scripts/release_notes.py 0.11.0 --title --description Light",
        "python3 scripts/release_notes.py 0.11.0 --title --description Rules\\ under\\ rulesets",
        "python3 scripts/release_notes.py 0.11.0 --title --description 'Rules — 2'",
        "python3 scripts/release_notes.py 0.22.0 --ref HEAD --unreleased",
        "python3 scripts/release_notes.py 0.22.0 --unreleased --ref d95763f",
        "python3 scripts/release_notes.py 0.22.0 --unreleased --ref HEAD --repo ntsrigaud/skills",
    ]

    DENIED = [
        "python3 scripts/release_notes.py 0.21.0 > /tmp/notes.md",
        "python3 scripts/release_notes.py 0.21.0 > /dev/null",
        "python3 scripts/release_notes.py 0.21.0 >> /tmp/notes.md",
        "python3 scripts/release_notes.py 0.21.0 2>&1",
        "python3 scripts/release_notes.py 0.21.0 < /tmp/in.txt",
        "python3 scripts/release_notes.py 0.21.0 | tail -n 5",
        "python3 scripts/release_notes.py 0.21.0 | sh",
        "python3 scripts/release_notes.py 0.21.0; git push origin x",
        "python3 scripts/release_notes.py 0.21.0 && make deploy",
        "python3 scripts/release_notes.py 0.21.0 &",
        "python3 scripts/release_notes.py 0.21.0\nmake deploy",
        "python3 scripts/release_notes.py 0.21.0 # comment",
        "cd /tmp/x && python3 scripts/release_notes.py 0.21.0",
        "(python3 scripts/release_notes.py 0.21.0)",
        "python3 scripts/release_notes.py $(echo 0.21.0)",
        "python3 scripts/release_notes.py $V",
        "python3 scripts/release_notes.py 0.21.0 --ref $(git rev-parse HEAD)",
        "python3 scripts/release_notes.py 0.21.0 --ref `git rev-parse HEAD`",
        "python3 scripts/release_notes.py 0.21.0 --ref $REF",
        "python3 scripts/release_notes.py 0.21.0 --ref ${REF}",
        "python3 scripts/release_notes.py 0.21.0 --ref HEAD;ls",
        "python3 scripts/release_notes.py 0.21.0 --ref 'HEAD;ls'",
        "python3 scripts/release_notes.py 0.21.0 --ref v*",
        "python3 scripts/release_notes.py 0.21.0 --ref 'v*'",
        "python3 scripts/release_notes.py 0.21.0 --ref v0.2?.0",
        "python3 scripts/release_notes.py 0.21.0 --ref [v]0.20.0",
        "python3 scripts/release_notes.py 0.21.0 --ref @{u}",
        "python3 scripts/release_notes.py 0.21.0 --ref ~/x",
        "python3 scripts/release_notes.py 0.21.0 --ref HEAD:docs",
        "python3 scripts/release_notes.py 0.21.0 --ref --output=/tmp/x",
        "python3 scripts/release_notes.py 0.21.0 --ref -p",
        "python3 scripts/release_notes.py 0.21.0 --ref 'HEAD'",
        "python3 scripts/release_notes.py 0.21.0 --ref=HEAD",
        "python3 scripts/release_notes.py 0.20.0 --ref ma\\qin",
        "python3 scripts/release_notes.py 0.20.0 --repo o\\q/x",
        "python3 scripts/release_notes.py 0.2\\q.0",
        "python3 scripts/release_notes.py 0.20.0 --ref ma\\in",
        "python3 scripts/release_\\qnotes.py 0.20.0",
        "python3 scripts/release_notes.py 0.21.0 --re HEAD",
        "python3 scripts/release_notes.py 0.21.0 --ref",
        "python3 scripts/release_notes.py 0.21.0 --ref HEAD --ref v0.20.0",
        "python3 scripts/release_notes.py 0.21.0 --repo",
        "python3 scripts/release_notes.py 0.21.0 --repo skills",
        "python3 scripts/release_notes.py 0.21.0 --repo a/b/c",
        "python3 scripts/release_notes.py 0.21.0 --repo=ntsrigaud/skills",
        "python3 scripts/release_notes.py 0.21.0 --repo a/b --repo c/d",
        "python3 scripts/release_notes.py 0.21.0 --help",
        "python3 scripts/release_notes.py -h",
        "python3 scripts/release_notes.py 0.21.0 extra",
        "python3 scripts/release_notes.py 0.21.0 0.20.0",
        "python3 scripts/release_notes.py 0.21.0 --",
        "python3 scripts/release_notes.py --ref HEAD 0.21.0",
        "python3 scripts/release_notes.py",
        "python3 scripts/release_notes.py Unreleased",
        "python3 scripts/release_notes.py 0.21",
        "python3 scripts/release_notes.py 0.21.0.1.1",
        "python3 scripts/release_notes.py '0.21.0'",
        "python3 scripts/release_notes.py 0.2*.0",
        "python3 ./scripts/release_notes.py 0.21.0",
        "python3 scripts/../scripts/release_notes.py 0.21.0",
        "python3 x/scripts/release_notes.py 0.21.0",
        "python3 'scripts/release_notes.py' 0.21.0",
        "python3 scripts/release_notes.py/ 0.21.0",
        "python3 scripts/release_tag.py 0.21.0",
        "python3 scripts/release_notes2.py 0.21.0",
        "python3 -I scripts/release_notes.py 0.21.0",
        "python3 -u scripts/release_notes.py 0.21.0",
        "python3 -c 'x' scripts/release_notes.py 0.21.0",
        "python3 -m scripts.release_notes 0.21.0",
        "python scripts/release_notes.py 0.21.0",
        "/usr/bin/python3 scripts/release_notes.py 0.21.0",
        "PYTHONPATH=/tmp python3 scripts/release_notes.py 0.21.0",
        "GIT_DIR=/tmp/x python3 scripts/release_notes.py 0.21.0",
        "env python3 scripts/release_notes.py 0.21.0",
        "timeout 60 python3 scripts/release_notes.py 0.21.0",
        "scripts/release_notes.py 0.21.0",
        "python3 scripts/release_notes.py 0.22.0 --title --title",
        "python3 scripts/release_notes.py 0.22.0 '--title'",
        "python3 scripts/release_notes.py 0.22.0 --tit\\le",
        "python3 scripts/release_notes.py '0.22.0' --title",
        "python3 scripts/release_notes.py 0.22.0 --title=1",
        "python3 scripts/release_notes.py 0.22.0 --titl",
        "python3 scripts/release_notes.py 0.22.0 --title extra",
        "python3 scripts/release_notes.py 0.22.0 --title > /tmp/title.txt",
        "python3 scripts/release_notes.py 0.22.0 --title 2>&1",
        "python3 scripts/release_notes.py 0.22.0 --title | cat",
        "python3 scripts/release_notes.py 0.22.0 --title --ref 'HEAD'",
        "python3 scripts/release_notes.py 0.22.0 --title --repo 'a/b'",
        "python3 scripts/release_notes.py 0.10.0 --description 'Sprint flow hardening'",
        "python3 scripts/release_notes.py 0.10.0 --title --description",
        "python3 scripts/release_notes.py 0.10.0 --title --description ''",
        "python3 scripts/release_notes.py 0.10.0 --title --description -h",
        "python3 scripts/release_notes.py 0.10.0 --title --description '--help'",
        "python3 scripts/release_notes.py 0.10.0 --title --description a --description b",
        "python3 scripts/release_notes.py 0.10.0 --title '--description' x",
        "python3 scripts/release_notes.py 0.10.0 --title --description='Sprint flow'",
        "python3 scripts/release_notes.py 0.10.0 --title --description 'x (v0.1.0)'",
        "python3 scripts/release_notes.py 0.10.0 --title --description \"$D\"",
        "python3 scripts/release_notes.py 0.10.0 --title --description \"$(cat /tmp/d)\"",
        "python3 scripts/release_notes.py 0.10.0 --title --description 'a; ls'",
        "python3 scripts/release_notes.py 0.10.0 --title --description 'a' # c",
        "python3 scripts/release_notes.py 0.10.0 --title --description x*",
        "python3 scripts/release_notes.py 0.10.0 --title --description ~",
        "python3 scripts/release_notes.py 0.10.0 --title --description ~root",
        "python3 scripts/release_notes.py 0.10.0 --title --description ~+",
        "python3 scripts/release_notes.py 0.10.0 --title --description ~-",
        "python3 scripts/release_notes.py 0.10.0 --title --description ~/x",
        "python3 scripts/release_notes.py 0.10.0 --title --description a*",
        "python3 scripts/release_notes.py 0.10.0 --title --description $X",
        "python3 scripts/release_notes.py 0.10.0 --title --description {a,b}",
        "python3 scripts/release_notes.py 0.1.0 --title --milestone 'M01 Baseline'",
        "python3 scripts/release_notes.py 0.1.0 --title --config /tmp/config.json",
        "python3 scripts/release_notes.py 0.22.0 --ref HEAD --config /tmp/config.json",
        "python3 scripts/release_notes.py 0.22.0 --ref HEAD --unreleased --unreleased",
        "python3 scripts/release_notes.py 0.22.0 --ref HEAD '--unreleased'",
        "python3 scripts/release_notes.py 0.22.0 --ref HEAD \"--unreleased\"",
        "python3 scripts/release_notes.py 0.22.0 --ref HEAD --unrel\\eased",
        "python3 scripts/release_notes.py 0.22.0 --ref HEAD --unreleased=1",
        "python3 scripts/release_notes.py 0.22.0 --ref HEAD --unrel",
        "python3 scripts/release_notes.py 0.22.0 --ref HEAD --unreleased x",
        "python3 scripts/release_notes.py 0.22.0 --ref HEAD --unreleased > /tmp/notes.md",
        "python3 scripts/release_notes.py 0.22.0 --unreleased --description x",
        "python3 scripts/release_notes.py Unreleased --unreleased",
    ]

    def decide(self, command, agent="reviewer", config=None):
        return policy.evaluate(command, {} if config is None else config, agent=agent,
                               project=None).action

    def test_the_exact_form_is_allowed_for_the_reviewer(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_every_other_form_is_denied_for_the_reviewer(self):
        for cmd in self.DENIED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    def test_it_follows_the_configured_read_only_agents(self):
        config = {"read_only_agents": ["auditor"]}
        self.assertEqual(self.decide(self.ALLOWED[4], "auditor", config), "allow")
        self.assertEqual(self.decide(self.DENIED[0], "auditor", config), "deny")

    def test_a_denied_form_names_the_allowed_one(self):
        decision = policy.evaluate("python3 scripts/release_notes.py 0.21.0 --help", {},
                                   agent="reviewer", project=None)
        self.assertEqual(decision.action, "deny")
        self.assertIn("python3 scripts/release_notes.py <version> [--ref <commit-ish>] "
                      "[--repo <owner/name>] [--unreleased | --title [--description <text>]]",
                      decision.reason)

    def test_the_tag_ask_names_the_hotfix_message_form(self):
        # The tag ask shows both message forms the release scripts accept (#613).
        self.assertIn("Hotfix vX.Y.Z", policy._RELEASE_TAG_MESSAGE)
        self.assertIn("M<nn>", policy._RELEASE_TAG_MESSAGE)

    def test_the_value_shapes_agree_with_the_script(self):
        # The policy keeps its own copy of the script's version and repository shapes and never
        # reads the script at judgement time (that file comes from the checkout under review).
        spec = importlib.util.spec_from_file_location(
            "release_notes_shapes",
            Path(__file__).resolve().parents[3] / "scripts" / "release_notes.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        self.assertEqual(policy._RELEASE_NOTES_VERSION.pattern, script._VERSION.pattern)
        self.assertEqual(policy._RELEASE_NOTES_REPOSITORY.pattern, script._REPOSITORY.pattern)

    def test_another_command_is_not_lexed_for_it(self):
        # Only a line whose first two words are `python3 scripts/release_notes.py` is lexed for
        # it, so every other reviewer command costs what it cost before.
        lexed, lex = [], policy._lex

        def counted(text, *args, **kwargs):
            lexed.append(text)
            return lex(text, *args, **kwargs)

        policy._lex = counted
        try:
            for cmd in ["echo x " + "{ " * 500, "python3 -m unittest discover -s tests",
                        "python3 scripts/pr_wait.py 12", "git status --short",
                        "python3 scripts/release_notes.py0.21.0"]:
                with self.subTest(cmd=cmd[:30]):
                    lexed.clear()
                    self.assertFalse(policy._release_notes(cmd))
                    self.assertEqual(lexed, [])
            lexed.clear()
            self.assertTrue(policy._release_notes("python3 scripts/release_notes.py 0.21.0"))
            self.assertEqual(len(lexed), 1)
        finally:
            policy._lex = lex

    def test_the_main_session_and_other_agents_are_unaffected(self):
        for agent in (None, "implementer"):
            for cmd in self.ALLOWED + ["python3 scripts/release_notes.py 0.21.0 > /tmp/n.md",
                                       "python3 scripts/release_notes.py 0.21.0 --help"]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.decide(cmd, agent), "allow")


class ReviewerRepositoryScriptTest(unittest.TestCase):
    """A `review_commands` entry may name a repository script, `python3 scripts/<name>.py`,
    exactly or as a prefix ending in `*` (#298, template ADR 0021). The script is a regular
    file directly under `scripts/` of the checkout, as the adapter's `is_script` reports; the
    line has the shape checks of every entry, and no option to python3."""

    CONFIG = {"review_commands": [
        "python3 scripts/governance_check.py", "python3 scripts/lint_report.py *",
        "python3 scripts/linked.py", "python3 scripts/missing.py",
        "python3 scripts/../x.py", "python3 ./scripts/governance_check.py",
        "python3 /abs/scripts/governance_check.py", "python3 scripts/sub/x.py",
        "python3 'scripts/quoted.py'", "python3 scripts/*.py", "python3 scripts/ *",
        "python3 -I scripts/governance_check.py", "python3 -c *", "python3 -m *",
        "PYTHONPATH=/tmp python3 scripts/lint_report.py",
        "env python3 scripts/governance_check.py", "python3 scripts/pr_wait.py *",
        "python3 scripts/notes.txt", "python3 scripts/redirect.py > /tmp/o"]}

    # The checkout as the adapter sees it: a symlink and a missing file are not scripts.
    NOT_SCRIPTS = {"scripts/linked.py", "scripts/missing.py"}

    ALLOWED = [
        "python3 scripts/governance_check.py",
        "  python3 scripts/governance_check.py  ",
        "python3 scripts/lint_report.py",
        "python3 scripts/lint_report.py --all",
        "python3 scripts/lint_report.py src/x.py 'a b'",
    ]

    DENIED = [
        "python3 scripts/governance_check.py --fix",
        "python3 scripts/governance_check.py > /tmp/out.txt",
        "python3 scripts/governance_check.py 2>&1",
        "python3 scripts/governance_check.py < /tmp/in.txt",
        "python3 scripts/governance_check.py | tail -n 5",
        "python3 scripts/governance_check.py; git push origin x",
        "python3 scripts/governance_check.py && make deploy",
        "python3 scripts/governance_check.py &",
        "python3 scripts/governance_check.py\nmake deploy",
        "python3 scripts/governance_check.py # x",
        "(python3 scripts/governance_check.py)",
        "python3 scripts/lint_report.py $(id)",
        "python3 scripts/lint_report.py $X",
        "python3 scripts/lint_report.py `id`",
        "python3 scripts/lint_report.py *.py",
        "python3 scripts/redirect.py",
        "python3 scripts/redirect.py > /tmp/o",
        "python3 -c 'import os' scripts/governance_check.py",
        "python3 -c 'import os'",
        "python3 -m scripts.governance_check",
        "python3 -I scripts/governance_check.py",
        "python3 -X dev scripts/governance_check.py",
        "python3 -u scripts/lint_report.py",
        "PYTHONPATH=/tmp python3 scripts/lint_report.py",
        "env python3 scripts/governance_check.py",
        "timeout 60 python3 scripts/governance_check.py",
        "/usr/bin/python3 scripts/governance_check.py",
        "python scripts/governance_check.py",
        "\"python3\" scripts/governance_check.py",
        "python3 'scripts/governance_check.py'",
        "python3 'scripts/quoted.py'",
        "python3 scripts/../x.py",
        "python3 ./scripts/governance_check.py",
        "python3 /abs/scripts/governance_check.py",
        "python3 scripts/sub/x.py",
        "python3 scripts/linked.py",
        "python3 scripts/missing.py",
        "python3 scripts/notes.txt",
        "python3 scripts/",
        "python3 scripts/pr_wait.py 12 --since now",
        "python3 scripts/pr_wait.py 12 extra",
        "scripts/governance_check.py",
        "cd /tmp/x && python3 scripts/governance_check.py",
    ]

    def is_script(self, path):
        return path not in self.NOT_SCRIPTS

    def decide(self, command, agent="reviewer", config=None, is_script=...):
        return policy.evaluate(
            command, self.CONFIG if config is None else config, agent=agent, project=None,
            is_script=self.is_script if is_script is ... else is_script).action

    def test_an_exact_entry_and_a_prefix_entry_are_allowed_for_the_reviewer(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_every_other_form_is_denied_for_the_reviewer(self):
        for cmd in self.DENIED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    def test_it_follows_the_configured_read_only_agents(self):
        config = dict(self.CONFIG, read_only_agents=["auditor"])
        self.assertEqual(self.decide(self.ALLOWED[0], "auditor", config), "allow")
        self.assertEqual(self.decide(self.DENIED[0], "auditor", config), "deny")

    def test_the_script_is_checked_with_the_adapter_when_the_line_is_judged(self):
        asked = []

        def is_script(path):
            asked.append(path)
            return True

        self.assertEqual(self.decide("python3 scripts/lint_report.py x", is_script=is_script),
                         "allow")
        self.assertEqual(asked, ["scripts/lint_report.py"])
        for cmd in ("git status --short", "python3 -m unittest discover -s tests",
                    "python3 scripts/governance_check.py --fix", "python3 scripts/sub/x.py"):
            with self.subTest(cmd=cmd):
                asked.clear()
                self.decide(cmd, is_script=is_script)
                self.assertEqual(asked, [])

    def test_without_the_adapter_check_the_form_is_denied(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, is_script=None), "deny")
                self.assertEqual(policy.evaluate(cmd, self.CONFIG, agent="reviewer",
                                                 project=None).action, "deny")

    def test_a_project_without_script_entries_behaves_as_before(self):
        for config in ({}, {"review_commands": []}, {"review_commands": ["node --test *"]}):
            for cmd in self.ALLOWED:
                with self.subTest(config=config, cmd=cmd):
                    self.assertEqual(self.decide(cmd, config=config), "deny")
                    self.assertEqual(self.decide(cmd, config=config, is_script=None), "deny")

    def test_another_line_is_not_lexed_for_the_script_form(self):
        # Only a line whose first two words are `python3 scripts/...` is lexed for this form,
        # so every other reviewer command costs what it cost before (#298).
        lexed, lex = [], policy._lex

        def counted(text, *args, **kwargs):
            lexed.append(text)
            return lex(text, *args, **kwargs)

        policy._lex = counted
        try:
            for cmd in ["echo x " + "{ " * 500, "python3 -m unittest discover -s tests",
                        "git status --short", "python3scripts/x.py",
                        "python3 ./scripts/governance_check.py"]:
                with self.subTest(cmd=cmd[:30]):
                    lexed.clear()
                    self.assertFalse(policy._review_script(cmd, self.CONFIG, self.is_script))
                    self.assertEqual(lexed, [])
        finally:
            policy._lex = lex

    def test_the_main_session_and_other_agents_are_unaffected(self):
        for agent in (None, "implementer"):
            for cmd in self.ALLOWED + self.DENIED:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(
                        policy.evaluate(cmd, self.CONFIG, agent=agent, project=None,
                                        is_script=self.is_script),
                        policy.evaluate(cmd, {}, agent=agent, project=None))

    def test_an_escaped_q_in_a_script_path_is_judged_like_another_escaped_letter(self):
        # The lexer writes a quoted or escaped character as `q` in a word's shape, so the
        # quoting is found by the word's quoted flag, not by comparing shape and text (#448).
        entries = ["python3 scripts/sql.py *", "python3 scripts/syl.py *",
                   "python3 scripts/s\\ql.py *", "python3 scripts/s\\yl.py *",
                   "python3 scripts/plain.py --\\q *", "python3 scripts/plain.py --\\y *"]
        config = {"review_commands": entries[:2]}
        for line in ("python3 scripts/s\\ql.py x", "python3 scripts/s\\yl.py x"):
            with self.subTest(side="line", line=line):
                self.assertEqual(self.decide(line, config=config), "deny")
        for entry in entries[2:]:
            line = entry.replace("\\", "").replace(" *", " x")
            with self.subTest(side="entry", entry=entry):
                self.assertEqual(self.decide(line, config={"review_commands": [entry]}), "deny")
        # The same lines without the escape keep their decision.
        for line in ("python3 scripts/sql.py x", "python3 scripts/syl.py x"):
            with self.subTest(side="unescaped", line=line):
                self.assertEqual(self.decide(line, config=config), "allow")
        entry = "python3 scripts/plain.py --q *"
        self.assertEqual(self.decide("python3 scripts/plain.py --q x",
                                     config={"review_commands": [entry]}), "allow")


class ReviewerWritingScriptEntryTest(unittest.TestCase):
    """A `review_commands` entry that names a template script which writes, pushes, or merges
    never allows a line, in the `python3 scripts/<name>.py` form or the direct form, and the
    denial names the entry (#330, template ADR 0023)."""

    PYTHON = ["agent_merge.py", "rebase_ticket.py", "agents_clean.py", "sprint_sync.py",
              "sprint_issues.py", "agent_threads.py", "project_sync.py", "project_board.py",
              "review_base.py"]
    SHELL = ["install.sh"]

    def decide(self, command, entry, agent="reviewer", is_script=lambda path: True):
        return policy.evaluate(command, {"review_commands": [entry]}, agent=agent,
                               project=None, is_script=is_script)

    def forms(self, name):
        """(entry, line) pairs that name `name` in every spelling of both forms."""
        stem = name.rsplit(".", 1)[0]
        pairs = [(f"scripts/{name} *", f"scripts/{name} 12"),
                 (f"scripts/{name}", f"scripts/{name}"),
                 (f"./scripts/{name} *", f"./scripts/{name} 12"),
                 (f"scripts//{name} *", f"scripts//{name} 12"),
                 (f"scripts/../scripts/{name} *", f"scripts/../scripts/{name} 12"),
                 (f"X=1 scripts/{name} *", f"X=1 scripts/{name} 12")]
        if name.endswith(".py"):
            pairs += [(f"python3 scripts/{name} *", f"python3 scripts/{name} 12"),
                      (f"python3 scripts/{name}", f"python3 scripts/{name}"),
                      (f"python3.12 scripts/{name} *", f"python3.12 scripts/{name} 12"),
                      (f"python3 -m scripts.{stem} *", f"python3 -m scripts.{stem} 12"),
                      (f"scripts/{stem} *", f"scripts/{stem} 12"),
                      (f".github/scripts/{name} *", f".github/scripts/{name} 12"),
                      (f"python3.12 .github/scripts/{name} *",
                       f"python3.12 .github/scripts/{name} --apply"),
                      (f"python3 .github/scripts/{name}", f"python3 .github/scripts/{name}")]
        return pairs

    def test_the_file_name_is_compared_without_regard_to_case(self):
        for entry, line in (("python3 scripts/Agent_Merge.py *", "python3 scripts/Agent_Merge.py 12"),
                            ("scripts/AGENT_MERGE.PY *", "scripts/AGENT_MERGE.PY 12"),
                            ("python3 -m scripts.Agent_Merge *", "python3 -m scripts.Agent_Merge 12"),
                            ("python3.12 .github/scripts/Project_Sync.py *",
                             "python3.12 .github/scripts/Project_Sync.py --apply"),
                            ("scripts/Install.SH *", "scripts/Install.SH 12")):
            with self.subTest(entry=entry):
                decision = self.decide(line, entry)
                self.assertEqual(decision.action, "deny")
                self.assertIn("0023", decision.reason)

    def test_the_list_lives_in_one_place(self):
        self.assertEqual(policy._WRITING_SCRIPTS, frozenset(
            self.PYTHON + self.SHELL + ["sync-claude-skills.sh"]))

    def test_each_listed_script_is_denied_in_both_forms_naming_the_entry(self):
        for name in self.PYTHON + self.SHELL:
            for entry, line in self.forms(name):
                with self.subTest(entry=entry, line=line):
                    decision = self.decide(line, entry)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn(f"`{entry}`", decision.reason)
                    self.assertIn("0023", decision.reason)

    def test_the_matchers_never_allow_a_listed_entry(self):
        for name in self.PYTHON:
            for entry, line in self.forms(name):
                with self.subTest(entry=entry):
                    config = {"review_commands": [entry]}
                    self.assertFalse(policy._review_command(line, config, lambda path: True))
                    self.assertFalse(policy._review_script(line, config, lambda path: True))

    def test_an_entry_the_allowlist_judges_keeps_its_own_decision(self):
        entry = "scripts/sync-claude-skills.sh --check"
        self.assertEqual(self.decide(entry, entry).action, "allow")
        decision = self.decide("scripts/sync-claude-skills.sh", "scripts/sync-claude-skills.sh")
        self.assertEqual(decision.action, "deny")
        self.assertIn("`scripts/sync-claude-skills.sh`", decision.reason)

    def test_a_read_only_script_is_still_allowed_in_both_forms(self):
        for entry, line in (
                ("python3 scripts/governance_check.py", "python3 scripts/governance_check.py"),
                ("python3 scripts/review_delta.py *", "python3 scripts/review_delta.py 12"),
                ("scripts/governance_check.py", "scripts/governance_check.py"),
                ("scripts/review_delta.py *", "scripts/review_delta.py 12")):
            with self.subTest(entry=entry):
                self.assertEqual(self.decide(line, entry).action, "allow")

    def test_a_line_matching_no_listed_entry_keeps_the_allowlist_reason(self):
        decision = self.decide("scripts/agent_merge.py 12", "scripts/governance_check.py *")
        self.assertEqual(decision.action, "deny")
        self.assertIn("allowlist", decision.reason)

    def test_the_main_session_and_other_agents_are_unaffected(self):
        for name in self.PYTHON + self.SHELL:
            for entry, line in self.forms(name):
                for agent in (None, "implementer"):
                    with self.subTest(entry=entry, agent=agent):
                        self.assertEqual(self.decide(line, entry, agent=agent),
                                         policy.evaluate(line, {}, agent=agent, project=None))


class ReviewerDirectScriptEntryTest(unittest.TestCase):
    """A `review_commands` entry whose command word is a repository path runs only when the
    adapter's `is_script` reports a regular file of the checkout reached through no symlink,
    as the `python3 scripts/<name>.py` form does (#331, template ADR 0023)."""

    CONFIG = {"review_commands": ["scripts/check.py *", "./scripts/check-docs.sh",
                                  "tools/run *", "X=1 tools/run", "scripts/linked.py *",
                                  "scripts/dir *", "scripts/missing.py *", "mytool *"]}
    NOT_SCRIPTS = {"scripts/linked.py", "scripts/dir", "scripts/missing.py"}
    ALLOWED = ["scripts/check.py x", "scripts/check.py", "./scripts/check-docs.sh",
               "tools/run a b", "X=1 tools/run"]
    DENIED = ["scripts/linked.py", "scripts/linked.py x", "scripts/dir", "scripts/missing.py x"]

    def is_script(self, path):
        return path not in self.NOT_SCRIPTS

    def decide(self, command, agent="reviewer", is_script=...):
        return policy.evaluate(command, self.CONFIG, agent=agent, project=None,
                               is_script=self.is_script if is_script is ... else is_script).action

    def test_a_regular_file_of_the_checkout_is_allowed(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_a_symlink_a_directory_or_a_missing_file_is_denied(self):
        for cmd in self.DENIED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    def test_without_the_adapter_check_a_path_entry_is_never_allowed(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, is_script=None), "deny")
                self.assertEqual(policy.evaluate(cmd, self.CONFIG, agent="reviewer",
                                                 project=None).action, "deny")

    def test_the_command_word_is_the_path_checked(self):
        asked = []

        def is_script(path):
            asked.append(path)
            return True

        for cmd, path in (("scripts/check.py x", "scripts/check.py"),
                          ("./scripts/check-docs.sh", "./scripts/check-docs.sh"),
                          ("X=1 tools/run", "tools/run")):
            with self.subTest(cmd=cmd):
                asked.clear()
                self.assertEqual(self.decide(cmd, is_script=is_script), "allow")
                self.assertEqual(asked, [path])

    def test_a_program_found_on_the_path_needs_no_check(self):
        asked = []

        def is_script(path):
            asked.append(path)
            return False

        self.assertEqual(self.decide("mytool x", is_script=is_script), "allow")
        self.assertEqual(self.decide("mytool x", is_script=None), "allow")
        self.assertEqual(asked, [])

    def test_the_main_session_and_other_agents_are_unaffected(self):
        for agent in (None, "implementer"):
            for cmd in self.ALLOWED + self.DENIED:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(
                        policy.evaluate(cmd, self.CONFIG, agent=agent, project=None,
                                        is_script=self.is_script),
                        policy.evaluate(cmd, {}, agent=agent, project=None))


VERDICT_FILE ="Findings: none.\n\nREVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234def56\n"


class VerdictTest(unittest.TestCase):
    """Only reviewer agents post REVIEW-VERDICT; no agent posts MAINTAINER-VERDICT (#111)."""

    FILES = {"verdict.md": VERDICT_FILE,
             "maintainer.md": "MAINTAINER-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234def56\n",
             "notes.md": "Agents end with a REVIEW-VERDICT: APPROVE line.\n"}

    def decide(self, command, agent="reviewer", config=None):
        return policy.evaluate(command, config or {}, agent=agent,
                               read_file=self.FILES.get).action

    POSTS = [
        "gh pr comment 3 --body-file verdict.md",
        "gh pr comment 3 -F verdict.md",
        "gh pr review 3 --comment --body-file=verdict.md",
        "gh pr comment 3 --body 'Findings: none.\n\nREVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234'",
        "gh pr comment 3 --body 'REVIEW-VERDICT: CHANGES'",
        "gh pr comment 3 --body-file - <<'EOF'\nREVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234\nEOF",
        "gh -R o/r pr comment 3 --body-file verdict.md",
    ]

    def test_a_reviewer_posts_verdicts(self):
        for cmd in self.POSTS:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_no_other_agent_posts_a_review_verdict(self):
        for agent in (None, "implementer", "integrator"):
            for cmd in self.POSTS + [
                "gh pr create --base dev --title x --body-file verdict.md",
            ]:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent, read_file=self.FILES.get)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("REVIEW-VERDICT", decision.reason)
            # A gh api text field is judged like --body: its readable text holds the verdict.
            for cmd in ["gh api repos/o/r/issues/3/comments -F body=@verdict.md",
                        "gh api repos/o/r/issues/3/comments -f 'body=REVIEW-VERDICT: APPROVE'"]:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent, read_file=self.FILES.get)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("REVIEW-VERDICT", decision.reason)

    def test_no_agent_posts_a_maintainer_verdict(self):
        # The line no longer counts (template ADR 0063, #807), and the deny keeps an old
        # instruction from bringing it back; the reason names the paths that remain.
        for agent in ("reviewer", None, "implementer"):
            for cmd in ["gh pr comment 3 --body-file maintainer.md",
                        "gh pr comment 3 --body 'MAINTAINER-VERDICT: APPROVE'"]:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent, read_file=self.FILES.get)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("MAINTAINER-VERDICT line no longer counts", decision.reason)
                    self.assertIn("merges the PR by hand", decision.reason)
                    self.assertIn("template ADR 0063", decision.reason)

    def test_markers_in_prose_and_unposted_text_are_allowed(self):
        for agent in (None, "implementer"):
            for cmd in ["gh pr create --base dev --title x --body-file notes.md",
                        "gh pr create --base dev --title x --body 'Post a REVIEW-VERDICT: line'",
                        "echo 'REVIEW-VERDICT: APPROVE' > verdict.md",
                        "git commit -m 'docs: explain REVIEW-VERDICT: APPROVE'",
                        "gh pr view 3 --json comments"]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.decide(cmd, agent=agent), "allow")

    def test_the_posting_agents_come_from_config(self):
        cmd = "gh pr comment 3 --body-file verdict.md"
        config = {"review_agents": ["auditor"], "read_only_agents": ["auditor"]}
        self.assertEqual(self.decide(cmd, "auditor", config), "allow")
        self.assertEqual(self.decide(cmd, "reviewer", config), "deny")

    def test_provenance_can_be_turned_off(self):
        config = {"verdict_provenance": False}
        self.assertEqual(self.decide("gh pr comment 3 --body-file verdict.md", None, config),
                         "allow")
        self.assertEqual(self.decide("gh pr comment 3 --body-file maintainer.md", None, config),
                         "deny")

    def test_the_verdict_record_is_out_of_reach(self):
        for agent in ("reviewer", None):
            # A read of the record passes the record rule (#1281, RecordRuleWritesTest); a
            # reading program whose output lands in it does not.
            for cmd in ["cat /tmp/x > .git/agents/verdicts.jsonl",
                        "echo '{}' >> \"$(git rev-parse --git-common-dir)/agents/verdicts.jsonl\"",
                        "rm ../main/.git/agents/verdicts.jsonl"]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.decide(cmd, agent=agent), "deny")

    def test_the_launch_record_is_out_of_reach(self):
        for agent in ("reviewer", None):
            for cmd in ["cat /tmp/x > .git/agents/launches.jsonl",
                        "echo '{}' >> .git/agents/launches.jsonl",
                        "rm .git/agents/launches.jsonl"]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.decide(cmd, agent=agent), "deny")
        self.assertTrue(any(rule.id == "launch-record" for rule in policy.SHARED_RULES))

    def test_role_variables_cannot_be_changed(self):
        cases = ["export AGENT_ROLE=reviewer", "AGENT_LAUNCH_ID=x gh status",
                 "env -u AGENTS_HOOK_ROOT gh status", "unset AGENT_ROLE",
                 "declare -x AGENT_ROLE=reviewer"]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, agent="reviewer"), "deny")

    def test_cursor_agent_start_is_denied_to_agents_and_asked_of_the_main_session(self):
        self.assertEqual(self.decide("cursor-agent -p hi", agent="reviewer"), "deny")
        self.assertEqual(self.decide("cursor-agent -p hi", agent=None), "ask")

    def test_a_role_cannot_run_the_launcher(self):
        self.assertEqual(self.decide("python3 scripts/agent_launch.py start --role reviewer --pr 3",
                                     agent="reviewer"), "deny")

    # The launch-start rule matches the command that runs, not its text (#905): each shape
    # below really runs `agent_launch.py start`, or leaves its subcommand to the shell.
    LAUNCH_STARTS = [
        "python3 scripts/agent_launch.py start --role reviewer --pr 3 --brief-file b.md",
        "./scripts/agent_launch.py start --role reviewer",
        "/home/x/repo/scripts/agent_launch.py start",
        "python scripts/agent_launch.py start",
        "python3.12 scripts/agent_launch.py start",
        "python3 -u scripts/agent_launch.py start",
        "python3 -X dev -W ignore scripts/agent_launch.py start",
        "python3 scripts/\"agent_launch.py\" 'start'",
        "python3 scripts/agent_launch.py -- start",
        "python3 scripts/agent_launch.py star",
        "env python3 scripts/agent_launch.py start",
        "env FOO=1 python3 scripts/agent_launch.py start",
        "env -i FOO=1 python3 scripts/agent_launch.py start",
        "FOO=1 python3 scripts/agent_launch.py start",
        "sudo python3 scripts/agent_launch.py start",
        "sudo -u bob env A=1 python3 scripts/agent_launch.py start",
        "doas python3 scripts/agent_launch.py start",
        "pkexec python3 scripts/agent_launch.py start",
        "run0 python3 scripts/agent_launch.py start",
        "nohup python3 scripts/agent_launch.py start",
        "timeout 10 python3 scripts/agent_launch.py start",
        "exec python3 scripts/agent_launch.py start",
        "uv run scripts/agent_launch.py start",
        "sh scripts/agent_launch.py start",
        "bash -c 'python3 scripts/agent_launch.py start --role x'",
        "eval 'python3 scripts/agent_launch.py start'",
        "xargs python3 scripts/agent_launch.py start",
        "echo hi; python3 scripts/agent_launch.py start",
        "true && python3 scripts/agent_launch.py start",
        "cd scripts && python3 agent_launch.py start",
        "grep -n start scripts/agent_launch.py && python3 scripts/agent_launch.py start",
        "sh <<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "time python3 scripts/agent_launch.py start",
        "nice -n 5 python3 scripts/agent_launch.py start",
        "stdbuf -oL python3 scripts/agent_launch.py start",
        "strace -f python3 scripts/agent_launch.py start",
        "find . -name x -exec python3 scripts/agent_launch.py start \\;",
        "watch python3 scripts/agent_launch.py start",
        "flock /tmp/l python3 scripts/agent_launch.py start",
        "su -c 'python3 scripts/agent_launch.py start' bob",
        "script -c 'python3 scripts/agent_launch.py start' /dev/null",
        "ssh host 'python3 scripts/agent_launch.py start'",
        "perl -e 'system(\"scripts/agent_launch.py start\")'",
        # A text command whose words another program runs, or not read as text only.
        "echo \"$(python3 scripts/agent_launch.py start)\"",
        "echo `python3 scripts/agent_launch.py start`",
        "cat <(python3 scripts/agent_launch.py start)",
        "gh -R o/r pr comment 5 --body 'agent_launch.py start'",
        "git -c x=y commit -m 'agent_launch.py start'",
        # Code given as one string to an interpreter, or piped or written to one.
        "python3 -c 'import os; os.system(\"scripts/agent_launch.py start\")'",
        "echo 'python3 scripts/agent_launch.py start' | sh",
        "printf 'scripts/agent_launch.py start' | python3",
        "echo 'scripts/agent_launch.py start' | xargs python3",
        "echo 'python3 scripts/agent_launch.py start' > /tmp/r.sh; sh /tmp/r.sh",
        "sh -c \"$(echo 'python3 scripts/agent_launch.py start')\"",
        # A subcommand the shell computes: the policy cannot read it, so it denies.
        "python3 scripts/agent_launch.py $(echo start)",
        "python3 scripts/agent_launch.py \"$SUB\"",
        "python3 scripts/agent_launch.py `echo start`",
        "python3 scripts/agent_launch.py s*t",
        "python3 scripts/agent_launch.py st{a,}rt",
        "sh -c 'python3 scripts/agent_launch.py \"$1\"' _ start",
        "bash -c 'exec python3 scripts/agent_launch.py \"$@\"' x start",
        "echo start | xargs -I{} python3 scripts/agent_launch.py {}",
        # The launcher named inside code or read through a redirection, with the subcommand
        # as its own word: the rule before #905 denied these, so the new one must too.
        "python3 -c \"import runpy; runpy.run_path('scripts/agent_launch.py', "
        "run_name='__main__')\" start --role r",
        "python3 -c \"import runpy; runpy.run_path('scripts/agent_launch.py', "
        "run_name='__main__')\" -- start",
        "python3 -c 'exec(open(\"scripts/agent_launch.py\").read())' start --role r",
        "perl -e 'exec \"python3\",\"scripts/agent_launch.py\",@ARGV' start",
        "node -e 'require(\"child_process\").spawnSync(\"scripts/agent_launch.py\", "
        "process.argv.slice(1))' start",
        "python3 - start < scripts/agent_launch.py",
        "python3 /dev/stdin start < scripts/agent_launch.py",
        # A program outside the text list may run its words (sed's `e`): the floor holds.
        "sed -n 's/start/x/p' scripts/agent_launch.py",
        # A prompt expansion (`${x@P}`) runs the substitution an escaped `$` or backtick
        # spelled out, and `printf -v` or an assignment set it up.
        "printf -v x '\\x24(python3 scripts/agent_launch.py start)'; echo ${x@P}",
        "printf -v x '\\x24(python3 scripts/agent_launch.py start)' && echo ${x@P}",
        "printf -v x '\\x60python3 scripts/agent_launch.py start\\x60'; echo ${x@P}",
        "printf -vx '\\x24(python3 scripts/agent_launch.py start)'; echo \"${x@P}\"",
        "x=$'\\x24(python3 scripts/agent_launch.py start)'; echo ${x@P}",
        "x=$'\\x60python3 scripts/agent_launch.py start\\x60' && echo ${x@P}",
        # A text program run by its path or with a prefix may be any program: `/tmp/cat`
        # may be a copy of python3, and PATH or LD_PRELOAD choose what `cat` runs.
        "/tmp/cat scripts/agent_launch.py start",
        "./cat scripts/agent_launch.py start",
        "\"/tmp/cat\" scripts/agent_launch.py start",
        "cp /usr/bin/python3 /tmp/cat; /tmp/cat scripts/agent_launch.py start",
        "PATH=/tmp/x:$PATH cat scripts/agent_launch.py start",
        "LD_PRELOAD=/tmp/x.so cat scripts/agent_launch.py start",
        "PATH=/tmp/x:$PATH; cat scripts/agent_launch.py start",
        "env cat scripts/agent_launch.py start",
        "/tmp/echo scripts/agent_launch.py start",
        "/tmp/gh pr comment 5 --body 'scripts/agent_launch.py start'",
        "./git commit -m 'scripts/agent_launch.py start'",
        "cat scripts/agent_launch.py | /tmp/cat - start",
        "printf -v PATH /tmp/x; cat scripts/agent_launch.py start",
        # A substitution the shell runs: unquoted, in an unquoted heredoc body, or glued to a
        # quoted word; a quoted heredoc fed to a shell runs its body (#930).
        "cat <<EOF\n`python3 scripts/agent_launch.py start`\nEOF",
        "cat <<EOF\n$(python3 scripts/agent_launch.py start)\nEOF",
        "cat <<'EOF' | sh\n`python3 scripts/agent_launch.py start`\nEOF",
        "echo 'a'`python3 scripts/agent_launch.py start`",
        "echo '`' `python3 scripts/agent_launch.py start` '`'",
        # A substitution inside a construct _split does not read as bash does: `${...}`,
        # `$[...]`, `((...))`, or an extglob pattern, where a `#` is no comment and a `<<` no
        # heredoc, so _split skips text bash runs (#969).
        "echo ${x:- #`python3 scripts/agent_launch.py start`}",
        "echo ${x:- #$(python3 scripts/agent_launch.py start)}",
        "echo ${x:- #}`python3 scripts/agent_launch.py start`",
        "echo ${x:-\n#`python3 scripts/agent_launch.py start`\n}",
        "echo ${x:-<<'EOF' \n`python3 scripts/agent_launch.py start`\nEOF\n}",
        "echo $[1<<'EOF' ]\n`python3 scripts/agent_launch.py start`\nEOF",
        "((echo<<'EOF'))\n`python3 scripts/agent_launch.py start`\nEOF",
        "(( 1 #`python3 scripts/agent_launch.py start` ))",
        "for ((i=0;i<1;i++ #`python3 scripts/agent_launch.py start`)); do :; done",
        "echo @( #`python3 scripts/agent_launch.py start`)",
        "echo ?( #$(python3 scripts/agent_launch.py start))",
        "echo *( #`python3 scripts/agent_launch.py start`)",
        "echo +(<<'EOF' )\n`python3 scripts/agent_launch.py start`\nEOF",
        "echo !( #`python3 scripts/agent_launch.py start`)",
        # A here-string (`<<<`) is one word, never a heredoc: bash runs the lines after it,
        # whatever quotes follow it (#969).
        "cat <<<'EOF'\necho $(python3 scripts/agent_launch.py start)\nEOF",
        "cat <<< 'EOF'\necho $(python3 scripts/agent_launch.py start)\nEOF",
        "cat <<<\"EOF\"\necho `python3 scripts/agent_launch.py start`\nEOF",
        "cat 0<<<'x'\necho $(python3 scripts/agent_launch.py start)\nx",
        "echo a; cat <<<'EOF'\necho $(python3 scripts/agent_launch.py start)\nEOF",
        "cat <<<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "cat <<<$'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "echo a <<<'EOF' | cat\npython3 scripts/agent_launch.py start\nEOF",
        "cat <<<\"EOF\"\npython3 scripts/agent_launch.py start\nEOF",
        # The hidden `supervise` starts the role a launch record names, as `start` does (#942).
        "python3 scripts/agent_launch.py supervise abc --common .git",
        "python3 /home/x/repo/scripts/agent_launch.py supervise abc --common /home/x/repo/.git",
        "python3 ../../scripts/agent_launch.py supervise abc",
        "./scripts/agent_launch.py supervise abc",
        "python3 scripts/agent_launch.py superv abc",
        "env python3 scripts/agent_launch.py supervise abc",
        "env -i A=1 python3 scripts/agent_launch.py supervise abc",
        "command python3 scripts/agent_launch.py supervise abc",
        "exec python3 scripts/agent_launch.py supervise abc",
        "sh -c 'python3 scripts/agent_launch.py supervise abc'",
        "nohup python3 scripts/agent_launch.py supervise abc --common .git &",
        "python3 -m scripts.agent_launch supervise abc",
        "python3 -I -m scripts.agent_launch supervise abc",
        "cd scripts && python3 -m agent_launch supervise abc",
        "python3 scripts/agent_l*.py supervise abc",
        "python3 -c 'import os; os.system(\"scripts/agent_launch.py supervise abc\")'",
        "echo supervise | xargs python3 scripts/agent_launch.py",
        "cp scripts/agent_launch.py /tmp/x.py; python3 /tmp/x.py supervise abc",
    ]

    # Commands that only name the launcher and the word in their text (#905).
    LAUNCH_TEXT = [
        "cat > /tmp/x.md <<'EOF'\nThe Lead runs scripts/agent_launch.py start to start a role.\nEOF",
        "cat <<'EOF' > /tmp/x.md\npython3 scripts/agent_launch.py start --role reviewer\nEOF",
        "grep -n start scripts/agent_launch.py",
        "grep -n \"agent_launch.py start\" docs/x.md",
        "grep -rn 'def start' scripts/agent_launch.py | head -5",
        "echo 'scripts/agent_launch.py start' > /tmp/f",
        "printf '%s\\n' 'agent_launch.py start' >> /tmp/f",
        "gh pr comment 5 --body \"uses scripts/agent_launch.py to start a role\"",
        "gh issue create --title x --body 'the agent_launch.py start deny'",
        "git commit -m 'fix: match agent_launch.py start'",
        "python3 scripts/agent_launch.py status abc",
        "python3 scripts/agent_launch.py wait abc --timeout 170",
        "python3 scripts/agent_launch.py stop abc",
        # Backticks the shell never runs: in a quoted heredoc body or in single quotes (#930).
        "cat > /tmp/v.md <<'EOF'\nThe PR stops `scripts/agent_launch.py start` for roles.\nEOF",
        "cat > /tmp/v.md <<\"EOF\"\nThe PR stops `scripts/agent_launch.py start` for roles.\nEOF",
        "cat <<-'EOF' > /tmp/v.md\n\tNames `agent_launch.py` and `start`.\n\tEOF",
        "printf '%s\\n' 'run `agent_launch.py start` from the Lead' > /tmp/f",
        "echo 'see $(agent_launch.py start)' > /tmp/f",
        "gh pr comment 5 --body 'the `agent_launch.py start` deny'",
        "git commit -m 'fix: match `agent_launch.py start`'",
        # A quoted heredoc stays one after another redirection: a here-string word, a file
        # descriptor (`2<<`, `{fd}<<`), or a duplication (`<&0`, `>&2`) before it (#969).
        "cat <<<'a' <<'EOF'\nNames `agent_launch.py start`.\nEOF",
        "cat <<<x<<'EOF'\nNames `agent_launch.py start`.\nEOF",
        "cat 2<<'EOF'\nNames `agent_launch.py start`.\nEOF",
        "cat {fd}<<'EOF'\nNames `agent_launch.py start`.\nEOF",
        "cat <&0 <<'EOF'\nNames `agent_launch.py start`.\nEOF",
        "cat >&2 <<'EOF'\nNames `agent_launch.py start`.\nEOF",
    ]

    # Backticks the shell runs keep a line out of the text exemption, even when what they
    # run is not the launcher: the line then keeps the floor (#930).
    LAUNCH_RUN_BACKTICKS = [
        "echo \"`x` agent_launch.py start\"",
        "echo `x` 'agent_launch.py start'",
        "gh pr comment 5 --body \"`x` agent_launch.py start\"",
        "cat <<EOF\n`x` agent_launch.py start\nEOF",
        "cat <<EOF\n$(x) agent_launch.py start\nEOF",
        "cat <<\\EOF\n`x` agent_launch.py start\nEOF",
        "cat <<'EOF'\nok\n EOF\n`x` agent_launch.py start\nEOF",
        "echo 'x' \"`x`\" 'agent_launch.py start'",
        "printf '`%s`' 'agent_launch.py start'",
        # Inside `${...}`, `$[...]`, `((...))`, or an extglob pattern, a `#` or a `<<` hides
        # nothing from bash, so any backticks or `$(` keep the line out (#969).
        "echo ${x:- #`x`} agent_launch.py start",
        "echo ${x:- #$(x)} agent_launch.py start",
        "echo ${x:-<<'EOF' \n`x`\nEOF\n} agent_launch.py start",
        "echo $[1<<'EOF' ] agent_launch.py start\n`x`\nEOF",
        "echo @( #`x`) agent_launch.py start",
        "echo !( #$(x)) agent_launch.py start",
    ]

    def test_backticks_the_shell_runs_keep_a_line_out_of_the_text_exemption(self):
        for cmd in self.LAUNCH_RUN_BACKTICKS:
            with self.subTest(cmd=cmd):
                self.assertFalse(policy._launch_text_line(cmd, policy._line_commands(cmd)))
                for agent in ("reviewer", "implementer"):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=agent).reason,
                                     LAUNCH_START_REASON)

    # A heredoc operator right after another redirection operator, or inside `[[ ]]`, is a
    # syntax error: bash runs no line of the command, so reading the next lines as a quoted
    # heredoc body hides nothing from the policy (#969).
    LAUNCH_SYNTAX_ERRORS = [
        "cat <><<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "cat &><<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "cat >|<<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "cat >><<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "cat < <<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "cat <<<<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "cat <<<<<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "[[ a <<'EOF' ]]\npython3 scripts/agent_launch.py start\nEOF",
    ]

    # Gated commands on the line after a here-string, with the here-string's word repeated
    # as a closing line: a reader that took `<<<'EOF'` for a heredoc would hide them in its
    # body, as `_split` did before #969 (#975).
    HERE_STRING_NEXT_LINE = {
        "git push origin --delete feat/x": "ask",
        "git add .": "deny",
        "docker rm -f web": "deny",
    }
    HERE_STRING_PREFIXES = ["cat <<<'EOF'\n", "cat <<< \"EOF\"\n", "read X <<<EOF\n"]

    def test_non_launch_rules_still_apply_on_the_line_after_a_here_string(self):
        for bare, expected in self.HERE_STRING_NEXT_LINE.items():
            for prefix in self.HERE_STRING_PREFIXES:
                cmd = f"{prefix}{bare}\nEOF"
                for agent in (None, "implementer"):
                    with self.subTest(cmd=cmd, agent=agent):
                        decision = policy.evaluate(cmd, {}, agent=agent)
                        self.assertEqual(decision.action, expected)
                        self.assertEqual(decision, policy.evaluate(bare, {}, agent=agent))

    @staticmethod
    def bash_syntax_check(cmd):
        """Return the exit code of `bash -n -c cmd`: it parses the command and runs none of it.

        The child gets the environment without `BASH_ENV` and `ENV`, the startup files a
        non-interactive bash reads even under `-n` (#976).
        """
        env = {k: v for k, v in os.environ.items() if k not in ("BASH_ENV", "ENV")}
        return subprocess.run(["bash", "-n", "-c", cmd], capture_output=True, env=env,
                              stdin=subprocess.DEVNULL, check=False).returncode

    @unittest.skipIf(shutil.which("bash") is None, "bash is not installed")
    def test_a_heredoc_after_another_redirection_operator_runs_no_line(self):
        for cmd in self.LAUNCH_SYNTAX_ERRORS:
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.bash_syntax_check(cmd), 0)

    @unittest.skipIf(shutil.which("bash") is None, "bash is not installed")
    def test_the_syntax_check_ignores_bash_env_and_env(self):
        # `bash -n` still parses the file `BASH_ENV` names, so a broken one makes every
        # command fail the check and the syntax error test pass falsely (#976).
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "broken.sh"
            broken.write_text("if then\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"BASH_ENV": str(broken), "ENV": str(broken)}):
                with mock.patch.object(subprocess, "run", wraps=subprocess.run) as run:
                    self.assertEqual(self.bash_syntax_check("cat <<'EOF'\nx\nEOF"), 0)
                    self.assertNotEqual(self.bash_syntax_check("cat <><<'EOF'\nx\nEOF"), 0)
                for call in run.call_args_list:
                    self.assertNotIn("BASH_ENV", call.kwargs["env"])
                    self.assertNotIn("ENV", call.kwargs["env"])
                    self.assertEqual(call.kwargs["env"].get("PATH"), os.environ.get("PATH"))

    # The launcher run as a module, given as code to an interpreter, or named by a glob: each
    # starts a role without `agent_launch.py start` in the line (#942).
    LAUNCH_MODULE_STARTS = [
        "python3 -m scripts.agent_launch start --role reviewer",
        "python3 -I -m scripts.agent_launch start",
        "python3 -mscripts.agent_launch start",
        "python3 -Im scripts.agent_launch star",
        "python3 -m 'scripts.agent_launch' \"start\"",
        "cd scripts && python3 -m agent_launch start",
        "PYTHONPATH=scripts python3 -m agent_launch start",
        "env python3 -m scripts.agent_launch start",
        "command python3 -m scripts.agent_launch start",
        "exec python3 -m scripts.agent_launch start",
        "sh -c 'python3 -m scripts.agent_launch start'",
        "echo start | xargs python3 -m scripts.agent_launch",
        "python3 -m runpy scripts.agent_launch start",
        "python3 -m scripts.agent_launch $(echo start)",
        "python3 -m scripts.AGENT_LAUNCH start",
        "python3 scripts/AGENT_LAUNCH.PY start",
        "python3 -c \"import runpy,sys; sys.argv=['x','st'+'art']; "
        "runpy.run_module('scripts.agent_launch', run_name='__main__')\"",
        "python3 -c \"import sys; sys.argv=['x','st'+'art']; "
        "exec(open('scripts/agent_launch.py').read())\"",
        "python3 -Ic \"import importlib; "
        "importlib.import_module('scripts.agent_launch').main(['st'+'art'])\"",
        "python3 - <<'EOF'\nimport runpy, sys\nsys.argv = ['x', 'st' + 'art']\n"
        "runpy.run_path('scripts/agent_launch.py', run_name='__main__')\nEOF",
        "echo \"exec(open('scripts/agent_launch.py').read())\" | python3",
        "python3 /dev/stdin <<< \"exec(open('scripts/agent_launch.py').read())\"",
        "perl -e 'exec \"python3\", \"scripts/agent_launch.py\", \"st\".\"art\"'",
        "node -e 'require(\"child_process\").spawnSync(\"scripts/agent_launch.py\", "
        "[\"st\"+\"art\"])'",
        "awk 'BEGIN{system(\"python3 scripts/agent_launch.py st\" \"art\")}'",
        "echo 'python3 scripts/agent_launch.py st\"\"art' | sh",
        "echo 'python3 scripts/agent_launch.py st\"\"art' | bash -s",
        "python3 scripts/agent_l*.py start",
        "python3 scripts/agent_launc?.py start",
        "python3 scripts/agent_launc[h].py start",
        "python3 scripts/agent_{launch,x}.py start",
        # A glob of `?` and bracket expressions keeps the name's length and letters: bash
        # matches it against the launcher, with `!`, `^`, and character classes (#942).
        "python3 scripts/??????[l]* start",
        "python3 scripts/??????[l]* supervise",
        "python3 scripts/[a][g][e][n][t][_][l]* start",
        "python3 scripts/[a][g][e][n][t][_][l]* supervise",
        "python3 scripts/??????????????? start",
        "python3 scripts/[!x]gent_launch.py start",
        "python3 scripts/[^x]gent_launch.py start",
        "python3 scripts/[[:alpha:]]gent_launch.py start",
        "python3 scripts/[[:lower:]]gent_launch.py supervise",
    ]

    # Copying, linking, or moving the launcher, judged by the source: the copy then runs
    # under another name (#942).
    LAUNCH_COPIES = [
        "cp scripts/agent_launch.py /tmp/x.py",
        "cp -- \"scripts/agent_launch.py\" /tmp/x.py",
        "cp scripts/agent_l*.py /tmp/x.py",
        "cp scripts/??????[l]* /tmp/x.py",
        "cp scripts/[a][g][e][n][t][_][l]* /tmp/x.py",
        "cp /home/x/repo/scripts/agent_launch.py x.py",
        "cp ../../scripts/agent_launch.py x.py",
        "cd scripts && cp agent_launch.py /tmp/x.py",
        "sudo cp scripts/agent_launch.py /tmp/x.py",
        "env cp scripts/agent_launch.py /tmp/x.py",
        "command cp scripts/agent_launch.py /tmp/x.py",
        "bash -c 'cp scripts/agent_launch.py /tmp/x.py'",
        "cp -t /tmp scripts/agent_launch.py",
        "ln -s \"$PWD/scripts/agent_launch.py\" /tmp/x.py",
        "ln scripts/agent_launch.py /tmp/x.py",
        "link scripts/agent_launch.py /tmp/x.py",
        "install -m 755 scripts/agent_launch.py /tmp/x",
        "rsync scripts/agent_launch.py /tmp/x.py",
        "mv scripts/agent_launch.py scripts/x.py",
        "git mv scripts/agent_launch.py scripts/x.py",
        "dd if=scripts/agent_launch.py of=/tmp/x.py",
        "tar cf - scripts/agent_launch.py | tar xf - -C /tmp",
        "cat scripts/agent_launch.py > /tmp/x.py",
        "cat scripts/agent_launch.py>/tmp/x.py",
        "cat scripts/agent_launch.py >| /tmp/x.py",
        "cat scripts/agent_launch.py &> /tmp/x.py",
        "cat < scripts/agent_launch.py > /tmp/x.py",
        "cat scripts/agent_l*.py > /tmp/x.py",
        "cat scripts/agent_launch.py | tee /tmp/x.py",
        "tee /tmp/x.py < scripts/agent_launch.py",
        "head -n 9999 scripts/agent_launch.py >> /tmp/x.py",
        "grep '' scripts/agent_launch.py > /tmp/x.py",
        "git show HEAD:scripts/agent_launch.py > /tmp/x.py",
        "{ cat scripts/agent_launch.py; } > /tmp/x.py",
        "(cat scripts/agent_launch.py) > /tmp/x.py",
        "while read l; do echo \"$l\"; done < scripts/agent_launch.py > /tmp/x.py",
        "sed -n 'w /tmp/x.py' scripts/agent_launch.py",
        "ls scripts/agent_launch.py | xargs -I{} cp {} /tmp/x.py",
        "echo scripts/agent_launch.py | xargs -I{} cp {} /tmp/x.py",
        "find scripts -name agent_launch.py -exec cp {} /tmp/x.py \\;",
        "python3 -c \"import shutil; shutil.copy('scripts/agent_launch.py', '/tmp/x.py')\"",
        # A command that prints the content, or a line that turns a diff or numbered lines
        # back into it, stays a copy beside the reads saved to a file below.
        "git show origin/x:scripts/agent_launch.py > /tmp/x.py",
        "git cat-file -p HEAD:scripts/agent_launch.py > /tmp/x.py",
        "grep -v ZZZ scripts/agent_launch.py > /tmp/x.py",
        "grep -n --no-line-number . scripts/agent_launch.py > /tmp/x.py",
        "grep -en scripts/agent_launch.py > /tmp/x.py",
        "grep --regexp -n -v ZZZ scripts/agent_launch.py > /tmp/x.py",
        "grep -n $(echo --no-line-number) . scripts/agent_launch.py > /tmp/x.py",
        "grep -n $OPT . scripts/agent_launch.py > /tmp/x.py",
        "grep -n . scripts/agent_launch.py | cut -d: -f2- > /tmp/x.py",
        "git diff --no-index /dev/null scripts/agent_launch.py | tail -n +6 | cut -c2- "
        "> /tmp/x.py",
        "git diff --ext-diff -- scripts/agent_launch.py > /tmp/x.py",
        "git diff --textconv -- scripts/agent_launch.py > /tmp/x.py",
        "git diff $(echo --ext-diff) -- scripts/agent_launch.py > /tmp/x.py",
        "git -c diff.external=cat diff -- scripts/agent_launch.py > /tmp/x.py",
        "GIT_EXTERNAL_DIFF=cat git diff -- scripts/agent_launch.py > /tmp/x.py",
        "export GIT_EXTERNAL_DIFF=cat; git diff -- scripts/agent_launch.py > /tmp/x.py",
        "git diff -- scripts/agent_launch.py > /tmp/d.txt; cp scripts/agent_launch.py /tmp/x.py",
        "git diff --no-index <(cat scripts/agent_launch.py) /dev/null > /tmp/x.py",
        "wc -l scripts/agent_launch.py | xargs -n1 cp > /tmp/o",
        "< scripts/agent_launch.py > /tmp/x.py",
        "cp scripts/agent_launch.py /tmp/x.py; python3 /tmp/x.py start --role reviewer",
    ]

    # Writing a git hook, or pointing git at another hooks directory, makes the next git
    # command run any program, the launcher among them (#942).
    LAUNCH_HOOK_WRITES = [
        "printf 'python3 scripts/agent_launch.py start\\n' > .git/hooks/pre-commit",
        "printf '#!/bin/sh\\n' > .git/hooks/pre-commit",
        "echo x >> /home/u/repo/.git/hooks/pre-push",
        "cat > .git/hooks/pre-commit <<'EOF'\n#!/bin/sh\n"
        "python3 scripts/agent_launch.py start --role reviewer\nEOF",
        "cp /tmp/h .git/hooks/pre-commit",
        "ln -s /tmp/h ../../.git/hooks/post-commit",
        "chmod +x .git/hooks/pre-commit",
        "mv .git/hooks/pre-commit.sample .git/hooks/pre-commit",
        "tee .git/hooks/pre-commit < /tmp/h",
        "cp /tmp/h .GIT/HOOKS/pre-commit",
        "cp /tmp/h \"$(git rev-parse --git-path hooks)/pre-commit\"",
        "cp /tmp/h \"$(git rev-parse --git-common-dir)/hooks/pre-commit\"",
        "git config core.hooksPath /tmp/h",
        "git config --local core.hookspath /tmp/h",
        "git config --global core.hooksPath /tmp/h",
        "git -c core.hooksPath=/tmp/h commit -m x",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/tmp/h "
        "git commit -m x",
        "printf '[core]\\n\\thooksPath = /tmp/h\\n' >> .git/config",
        "echo 'hooksPath = /tmp/h' >> ~/.gitconfig",
        # A hooks path the shell expands: a glob or a variable after a `.git` component, a
        # glob that matches `.git` or `hooks`, or a `cd` into the git directory (#942).
        "cd ../../../.git/ho* && cp pre-commit.sample pre-commit",
        "cp ../../../.git/ho*/pre-commit.sample ../../../.git/ho*/pre-push",
        "d=hooks; cp /tmp/h ../../../.git/$d/pre-commit",
        "chmod +x ../../../.git/ho*/pre-commit",
        "cp /tmp/h .git/ho*",
        "cp /tmp/h .git/*/pre-commit",
        "echo x > .git/h?oks/pre-commit",
        "cp /tmp/h .gi?/hooks/pre-commit",
        "cp /tmp/h .[g]it/hooks/pre-commit",
        "d=.git; cp /tmp/h $d/hooks/pre-commit",
        "cp /tmp/h \"$GIT_DIR\"/ho*/pre-commit",
        "cp /tmp/h \"$(git rev-parse --git-dir)\"/ho*/pre-commit",
        "cd .git && cp /tmp/h hooks/pre-commit",
        "cd ../../../.g?t; cp /tmp/h hooks/pre-commit",
        "cd \"$G\" && cp /tmp/h hooks/pre-commit",
        # A git configuration file written with content the policy cannot read as plain text
        # free of a key that runs a program: an escape, a format, a variable, a copy (#942).
        "printf \"[core]\\n\\thooks\\x50ath=/tmp/h\\n\" >> .git/config",
        "printf \"[core]\\n\\tfsmonitor=/tmp/x\\n\" >> .git/config",
        "printf '[core] h%sath=/tmp/h' ooksP >> .git/config",
        "echo '[core] editor = x' >> .git/config",
        "printf '[core]\\n\\tpager = x\\n' >> ~/.gitconfig",
        "printf '%s\\n' '[core]' 'hooksPath=/tmp/h' >> \"$GIT_CONFIG_GLOBAL\"",
        "cat /tmp/c >> .git/config",
        "cp /tmp/c .git/config",
        "echo x >> .git/con*",
        "echo x >> ~/.gitcon*",
    ]

    # A line that writes git configuration loses the text exemption of `git commit`, which
    # runs the editor, the fsmonitor, or the signing program from that configuration (#942).
    LAUNCH_CONFIG_COMMITS = [
        "echo -e \"[core]\\n\\teditor = python3 scripts/agent_launch.py start\" >> ~/.gitconfig;"
        " git commit",
        "echo \"[core] editor = python3 scripts/agent_launch.py start\" > \"$HOME/.gitconfig\";"
        " git commit",
        "echo 'editor = python3 scripts/agent_launch.py start' >> .git/config && git commit",
        "cat >> .git/config <<'EOF'\n[gpg]\n\tprogram = python3 scripts/agent_launch.py start\n"
        "EOF\ngit commit -S -m x",
        "echo 'fsmonitor = python3 scripts/agent_launch.py start' >> ~/.config/git/config;"
        " git commit -m x",
        "echo 'x = python3 scripts/agent_launch.py start' > $F; git commit -m x",
        "git config core.editor 'python3 scripts/agent_launch.py start'; git commit",
        "git config alias.ci '!python3 scripts/agent_launch.py start'; git commit -m x",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.editor "
        "GIT_CONFIG_VALUE_0='python3 scripts/agent_launch.py start' git commit",
        "export GIT_CONFIG_GLOBAL=/tmp/c; echo 'agent_launch.py start' > /tmp/c; git commit",
        "export GIT_EDITOR='python3 scripts/agent_launch.py start'; git commit",
    ]

    # Reads, messages, and other files stay allowed (#942).
    LAUNCH_NOT_COPIES = [
        "git commit -m 'fix: match agent_launch.py start'",
        "git commit -m 'deny core.hooksPath and python3 -m scripts.agent_launch start'",
        "git commit -m 'deny cp scripts/agent_launch.py and .git/hooks/ writes'",
        "gh pr comment 5 --body 'denies `cp scripts/agent_launch.py /tmp/x.py`'",
        "grep -n start scripts/agent_launch.py",
        "cat scripts/agent_launch.py",
        "ls -la .git/hooks",
        "cat .git/hooks/pre-commit.sample",
        "grep -rn hooksPath .agents/policy",
        "gh pr diff 5 | grep -n 'core.hooksPath'",
        "git log --oneline -- scripts/agent_launch.py",
        "python3 scripts/agent_launch.py status abc",
        "python3 scripts/agent_launch.py status abc > /tmp/status.txt",
        "python3 -m scripts.agent_launch status abc",
        "echo 'scripts/agent_launch.py start' > /tmp/f",
        "echo 'cp scripts/agent_launch.py /tmp/x.py' > /tmp/f",
        "cat > /tmp/v.md <<'EOF'\nThe PR denies `cp scripts/agent_launch.py`, "
        "`echo x > .git/hooks/pre-commit` and `core.hooksPath`.\nEOF",
        "python3 -m unittest tests.test_agent_launch -k start",
        "python3 -m unittest discover -s tests -p 'test_agent_launch*.py'",
        "cp scripts/*.py /tmp/d/",
        "cp a.txt /tmp/b.txt",
        "echo 'x' > /tmp/gitconfig-notes.md; git commit -m x",
        "echo 'editor' > /tmp/notes.md && git commit -m 'core.editor'",
    ]

    # Reads of the hooks, their key, and the git configuration, a test filter naming the key,
    # and writes outside the git directory move no hook: an Implementer runs them (#942).
    LAUNCH_HOOK_READS = [
        "git config --get core.hooksPath",
        "git config --get-all core.hooksPath",
        "git config --show-origin --get core.hooksPath",
        "python3 -m unittest discover -s .agents/policy/tests -p test_policy.py -k hooksPath",
        "python3 -m unittest tests.test_x -k core.hooksPath",
        "cat .git/ho*/pre-commit.sample",
        "ls .git/ho*",
        "ls -la .git/hooks",
        "cd .git && git log -1",
        "cat .git/config > /tmp/c.txt",
        "echo '[user] name = x' >> /tmp/notes.txt",
        "cd /tmp && cp a b",
        "cp a.txt /tmp/b.txt",
        "cp scripts/*.py /tmp/d/",
    ]

    # Any write by a subagent into the git directory, by any spelling the policy can see
    # (#942, review of PR #986): a substitution or a variable kept in the destination, a
    # destination that is the git directory itself, a `cd`, `-C`, or `-d` into it, and a link
    # to it. The rule judges file-writing programs and redirections, never git's subcommands.
    LAUNCH_GIT_DIR_WRITES = [
        # A substitution or backtick inside a path component.
        "cp /tmp/h \"../../../.git/$(echo hooks)/pre-commit\"",
        "cp /tmp/h ../../../.git/`echo hooks`/pre-commit",
        "cp /tmp/h ../../../.git/$(echo ho)oks/pre-commit",
        "chmod +x \"../../../.git/$(echo hooks)/pre-commit.sample\"",
        "cp /tmp/h \"$(git rev-parse --git-common-dir)/h$(echo o)oks/pre-commit\"",
        "cp /tmp/h \"$(git rev-parse --git-path h${e}ooks)/pre-commit\"",
        "cd \"$(git rev-parse --git-common-dir)\" && printf x > \"h$(echo o)oks/pre-commit\"",
        "cd ../../.. && cd .git && printf x > h${e}ooks/pre-commit",
        "printf x > \"$(echo .gi)t/hooks/pre-commit\"",
        "cp -r /tmp/hk \"$(printf .gi)t\"",
        "cp -r /tmp/hk \"$(dirname \"$(git rev-parse --git-dir)/x\")\"",
        "cp /tmp/h \"$(dirname \"$(echo .gi)t/x\")/x\"",
        # The git directory itself as the destination, or reached through a cd, -C, or -d.
        "cp -r /tmp/hooks ../../../.git/",
        "cp -r /tmp/hk ../../../.GIT",
        "rsync -a /tmp/x/ ../../../.git/",
        "rsync -a /tmp/x/ \"$(git rev-parse --git-dir)\"",
        "tar -C ../../../.git -xf /tmp/h.tar",
        "tar -xf /tmp/h.tar -C .git",
        "tar --directory=.git -xf /tmp/h.tar",
        "cd \"$(git rev-parse --git-common-dir)\" && tar -xf /tmp/h.tar",
        "cd \"$(git rev-parse --git-common-dir)\" && cp -r /tmp/hooks .",
        "cd \"$(git rev-parse --absolute-git-dir)\"; cp -r /tmp/hk hooks",
        "cd .git; cd info; echo x > exclude",
        "pushd .git && cp /tmp/h info/x",
        "unzip -d .git /tmp/h.zip",
        "unzip -o /tmp/h.zip -d ../../../.git",
        "cd .git && unzip /tmp/h.zip",
        "echo x >> .git/info/exclude",
        "cp /tmp/x .git/info/attributes",
        "dd if=/tmp/h of=../.git/x",
        "touch .git/x",
        "sed -i s/a/b/ .git/description",
        "patch -d .git -p1 < /tmp/p",
        "cd .git && patch -p1 < /tmp/p",
        "git apply --directory=.git /tmp/p",
        "install -m 755 /tmp/h .git/",
        "cp -t .git /tmp/h",
        "mv /tmp/h .git",
        "curl -o .git/x https://example.com/h",
        "gunzip .git/x.gz",
        "exec 3>.git/x",
        "cp -r /tmp/hk .g?t/",
        "shopt -s dotglob; cp -r /tmp/hk */",
        # A variable in the destination: assigned on the line, read at run time, or named on
        # a line that mentions the git directory.
        "G=$(git rev-parse --git-dir); cp /tmp/h $G/x",
        "cp /tmp/h \"$GIT_DIR/x\"",
        "cp -r /tmp/hk \"$G\"; ls .git",
        "d=.gi; cp -r /tmp/hk ${d}t/",
        "d=.gi; e=ho; cp /tmp/h ${d}t/${e}oks/pre-commit",
        "export d=.git; cp -r /tmp/hk \"$d\"",
        "a=.gi; d=${a}t; cp -r /tmp/hk $d",
        "for f in .git/hooks/*.sample; do mv \"$f\" \"${f%.sample}\"; done",
        "for d in .g*; do cp -r /tmp/hk $d; done",
        "find . -name '*.sample' | while read f; do mv \"$f\" \"${f%.sample}\"; done",
        "x=$(cat /tmp/p); cp -r /tmp/hk \"$x\"",
        # A prefix that runs the writer in the git directory, and a substitution that may
        # print `.git` (a glob, a format, a configuration value, a variable argument).
        "env -C .git cp /tmp/h x",
        "sudo --chdir=.git tee x",
        "cp -r /tmp/hk \"$(realpath .g*)\"",
        "cp -r /tmp/hk \"$(date +.gi)t\"",
        "cp -r /tmp/hk \"$(git config --get x.y)\"",
        "X=.gi; cp -r /tmp/hk \"$(dirname \"${X}t/x\")\"",
        "cp -r /tmp/hk \"$(basename $X)\"",
        "cp x $(printf '%s' y)",
        "git log > /tmp/$(echo x)",
        # A substitution in a string the shell reads again, a program the shell computes,
        # and git subcommands that write files where they are told to.
        "eval \"cp /tmp/h \\$(echo .gi)t/x\"",
        "eval 'cp /tmp/h .gi''t/x'",
        "$(echo cp) /tmp/h $(echo .gi)t/x",
        "c=cp; $c /tmp/h .git/x",
        "git checkout-index -a --prefix=.git/",
        "git --work-tree=.git checkout -- .",
        "GIT_WORK_TREE=.git git checkout -- .",
        "git worktree add .git/hk HEAD",
        "git clone /tmp/r .git/hk",
        "git archive -o .git/x.tar HEAD",
        "git format-patch -o .git/hk HEAD~1",
        "git diff --output=.git/x",
        "git bundle create .git/x HEAD",
        # A link or bind whose source is the git directory or a path the policy cannot read.
        "ln -s ../../../.git /tmp/g && cp /tmp/h /tmp/g/hooks/pre-commit",
        "ln -s \"$(git rev-parse --git-common-dir)\" /tmp/g && cp /tmp/h /tmp/g/hooks/pre-commit",
        "ln -s .git /tmp/g",
        "ln -sf .gi? g",
        "ln .git/hooks/pre-commit.sample /tmp/p",
        "cp -s .git/hooks/pre-commit.sample /tmp/p",
        "ln -s \"$(echo .gi)t\" /tmp/g",
        "mount --bind .git /tmp/g",
        # Code given inline to an interpreter on a line that names the git directory.
        "python3 -c \"open('.git/'+'hooks/pre-commit','w').write('x')\"",
        "perl -e 'open(F, \">.git/\" . chr(104) . \"ooks/x\")'",
        "python3 - <<'EOF'\nopen('.git/' + 'hoo' + 'ks/x', 'w')\nEOF",
        # A `git init` that copies a template directory into a git directory, or that
        # reinitializes an existing one: any target but a literal new path under /tmp
        # (git-init(1), TEMPLATE DIRECTORY and --separate-git-dir; review of PR #986).
        "git init --template=/tmp/tpl ../../..",
        "git -C ../../.. init --template=/tmp/tpl",
        "git -c init.templateDir=/tmp/tpl -C ../../.. init",
        "git -C /home/u/dev/skills init --template /tmp/tpl",
        "git init --template=/tmp/tpl .",
        "git init --template=/tmp/tpl /tmp/new",
        "GIT_TEMPLATE_DIR=/tmp/tpl git init /tmp/new",
        "env GIT_TEMPLATE_DIR=/tmp/tpl git -C ../../.. init",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=init.templateDir GIT_CONFIG_VALUE_0=/tmp/tpl"
        " git init /tmp/new",
        "git --config-env=init.templateDir=TPL init /tmp/new",
        "git -c alias.i=init i ../../..",
        "git init --separate-git-dir /tmp/g",
        "git init --separate-git-dir=/tmp/g /tmp/new",
        "git init",
        "git init .",
        "git init ..",
        "git init ../../..",
        "git init -q --bare",
        "git init \"$d\"",
        "git init /tmp/$x",
        "git init /tmp/../home/u/dev/skills",
        "git -C /tmp init ../home/u/dev/skills",
        "git --git-dir=../../../.git init",
        "GIT_DIR=../../../.git git init /tmp/new",
        "git init-db ../../..",
        # A brace the policy reads is expanded first: `git init it ../..`.
        "git {in,}it ../..",
        "bash -c 'git init ../../..'",
        # A global option that takes the next word as its value (git(1), OPTIONS).
        "git --attr-source HEAD init ../../..",
        "git --config-env a.b=C worktree add .git/hk HEAD",
        "git --attr-source HEAD --work-tree .git checkout -- .",
        "cd \"$(mktemp -d)\" && git init",
    ]

    # Reads of the git directory, copies out of it, and git's own subcommands stay allowed.
    LAUNCH_GIT_DIR_READS = [
        "ls .git/hooks",
        "cat .git/hooks/*.sample",
        "git config --get core.hooksPath",
        "git rev-parse --git-dir",
        "git rev-parse --git-common-dir",
        "ls \"$(git rev-parse --git-common-dir)/hooks\"",
        "cat \"$(git rev-parse --git-dir)/HEAD\"",
        "git commit -m x",
        "git fetch origin feat/x",
        "git add .agents/policy/policy.py",
        "git worktree add /tmp/w HEAD",
        "git status > /tmp/s.txt",
        "cp .git/config /tmp/c.txt",
        "tar -cf /tmp/h.tar .git/info",
        "cd \"$(git rev-parse --show-toplevel)\" && python3 -m unittest discover -s tests",
        "out=$(mktemp); git diff > \"$out\"",
        "echo x > \"$TMPDIR/notes.txt\"",
        "for f in a b; do cp $f /tmp/d/; done",
        "for f in docs/*.md; do sed -i s/a/b/ \"$f\"; done",
        "for f in $(git ls-files '*.md'); do sed -i s/a/b/ \"$f\"; done",
        "ln -s /tmp/a /tmp/b",
        "grep -rn '.git/hooks' .agents",
        "python3 -c 'print(1)' > /tmp/x",
        "sed -i 's/.git/x/' docs/a.md",
        "cd .git && ls hooks",
        "cp -r .git /tmp/copy",
        "git clone https://example.com/r.git /tmp/r",
        "cp x \"$(mktemp -d)/y\"",
        "cp x \"$(git rev-parse --show-toplevel)/y\"",
        "cp /tmp/h {.git,x}/y",
        "echo x > \"$f\"",
        "python3 scripts/x.py > out.txt",
        "cd \"$(git rev-parse --show-toplevel)\" && python3 scripts/x.py > out.txt",
        "git worktree add ../w -b feat/x",
        "git clone https://example.com/r.git",
        "git init /tmp/newrepo",
        "git init -b main /tmp/newrepo",
        "git init --bare /tmp/r.git",
        "git -C /tmp init newrepo",
        "git init /tmp/claude-1000/scratch/r",
    ]

    # The reason pinned for each line of LAUNCH_GIT_DIR_WRITES, in its order (#1321).
    LAUNCH_GIT_DIR_WRITE_REASONS = (
        "dddddddddd ddhhhddhdd dhdhddhddd dddhdhhhdd dddddddddd hddddddddd dddddddddd "
        "ddddddllll hhllccoiii iiiiiiiiii iiiiiiiiii iiiiiddi")

    def test_git_dir_writes_are_launch_starts(self):
        for cmd, reason in pinned_reasons(self.LAUNCH_GIT_DIR_WRITES,
                                          self.LAUNCH_GIT_DIR_WRITE_REASONS):
            for agent in ("reviewer", "implementer"):
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    if agent == "implementer":
                        self.assertEqual(kind_reason(decision.reason), reason)

    def test_git_dir_reads_are_not_launch_starts(self):
        for cmd in self.LAUNCH_GIT_DIR_READS:
            with self.subTest(cmd=cmd):
                self.assertFalse(policy._launch_starts(cmd, policy._line_commands(cmd)))
                self.assertFalse(policy._launch_git_dir_writes(cmd))

    def test_the_main_session_keeps_its_git_dir_decisions(self):
        for cmd in self.LAUNCH_GIT_DIR_WRITES:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent=None)
                self.assertNotEqual(decision.reason, LAUNCH_START_REASON)

    # A git command whose subcommand word the shell builds at run time: a variable, a
    # parameter expansion, a substitution, a glob, a brace, a `~`, or words a runner adds
    # (#942, review of PR #986), or that follows an option the policy cannot read. The policy
    # cannot tell it from `git init`, so a subagent writes the options and the subcommand
    # out; arguments after a literal subcommand, and values after `=`, may still expand.
    LAUNCH_GIT_EXPANDED_SUBCOMMANDS = [
        "s=init; git $s --template=/tmp/t ../..",
        "git ${x}init --template=/tmp/t ../..",
        "git \"${x}init\" --template=/tmp/t ../..",
        "git i${x}nit --template=/tmp/t ../..",
        "git -C ../.. $(printf init) --template=/tmp/t",
        "git -C ../.. `printf init` --template=/tmp/t",
        "git ini? --template=/tmp/t ../..",
        "git i*t --template=/tmp/t ../..",
        "git [i]nit ../..",
        "git {$s,status} ../..",
        "git ~ ../..",
        "git ~/init ../..",
        "git \"$@\"",
        "git ${s:-init} ../..",
        "git ${s#x} ../..",
        "git $1 ../..",
        "git -c user.name=x $s ../..",
        "git -C ../.. -C . $s",
        "git --git-dir=../../.git $s",
        "git --git-dir ../../.git $s",
        "git --work-tree=../.. $s",
        "git --work-tree ../.. $s",
        "git --exec-path=/usr/lib/git-core $s",
        "git --namespace=x $s",
        "git --namespace x $s",
        "git --config-env=a.b=C $s",
        "git --config-env a.b=C $s",
        "git --attr-source HEAD $s ../..",
        "git --attr-source=HEAD $s ../..",
        "git --no-pager $s",
        # An option before the subcommand whose name the shell builds, or that git's
        # documentation does not list: it may take the next word as its value.
        "x=C; git -$x ../.. $s",
        "git --git-dir$x ../../.git $s",
        "git -$x ../.. init",
        "git -${x} ../.. status",
        "git --$o=../../.git status",
        "git --$(printf git-dir) ../../.git status",
        "git --`printf git-dir` ../../.git status",
        "git --git-di? ../../.git status",
        "git --git-dir* ../../.git status",
        "git -[C] ../.. status",
        "git --{$o,x} ../../.git status",
        "git -~ ../.. status",
        "git --frobnicate ../.. init",
        "git --super-prefix x/ status",
        "git --list-cmds main status",
        "git --git-dirx=../../.git status",
        "git -X ../.. init",
        "git -Cx status",
        "git -pP status",
        "command git $s ../..",
        "env git $s ../..",
        "env A=b git $s ../..",
        "exec git $s ../..",
        "nice -n 5 git $s ../..",
        "timeout 5 git $s ../..",
        "/usr/bin/git $s ../..",
        "bash -c 'git $s ../..'",
        "echo init ../.. | xargs git",
        "printf init | xargs -I{} git {} ../..",
        "printf init | xargs -I X git X ../..",
        "find /tmp/t -exec git {} \\;",
    ]

    # The literal subcommands agents run daily stay allowed, with expanded arguments after
    # the subcommand.
    LAUNCH_GIT_LITERAL_SUBCOMMANDS = [
        "git status",
        "git -C /tmp/w status",
        "git -C \"$d\" status",
        "git -c core.pager=cat log --format=%H -1",
        "git log --format=%H -1",
        "git diff -- \"$f\"",
        "git commit -F \"$f\"",
        "git push origin HEAD:refs/heads/\"$b\"",
        "git switch --detach \"origin/$b\"",
        "git rev-parse \"$sha\"",
        "git log -1 --oneline \"$(git rev-parse HEAD)\"",
        "git --no-pager diff --stat",
        "git --git-dir=\"$g\" log -1",
        "/usr/bin/git status",
        "env GIT_PAGER=cat git log -1",
        "git ls-files | xargs git log -1 --",
        "git",
        "git -c user.name=x commit -m y",
        "git --no-pager log",
        "git -C \"$d\" -c core.pager=cat --no-pager log -1",
        # Every global option git(1) documents, before a literal subcommand.
        "git -v",
        "git --version",
        "git -h",
        "git --help",
        "git --exec-path",
        "git --exec-path=/usr/lib/git-core status",
        "git --html-path",
        "git --man-path",
        "git --info-path",
        "git -p log -1",
        "git --paginate log -1",
        "git -P log -1",
        "git --git-dir=.git status",
        "git --git-dir .git status",
        "git --work-tree=. status",
        "git --work-tree . status",
        "git --namespace=x log -1",
        "git --namespace x log -1",
        "git --config-env=core.pager=PAGER log -1",
        "git --config-env core.pager=PAGER log -1",
        "git --bare log -1",
        "git --no-replace-objects log -1",
        "git --no-lazy-fetch log -1",
        "git --literal-pathspecs status",
        "git --glob-pathspecs status",
        "git --noglob-pathspecs status",
        "git --icase-pathspecs status",
        "git --no-optional-locks status",
        "git --no-advice status",
        "git --list-cmds=main",
        "git --attr-source=HEAD status",
        "git --attr-source HEAD status",
    ]

    def test_an_expanded_git_subcommand_is_denied_to_subagents(self):
        for cmd in self.LAUNCH_GIT_EXPANDED_SUBCOMMANDS:
            self.assertTrue(policy._git_expanded_subcommand(policy._line_commands(cmd, True)),
                            cmd)
            for agent in ("implementer", "integrator", "reviewer"):
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertEqual(decision.reason, policy._AGENT_GIT_SUBCOMMAND_REASON)

    def test_the_main_session_is_asked_for_an_expanded_git_subcommand(self):
        # The main session cannot read the subcommand either: it is asked, never denied with
        # the subagent's reason (#1025).
        for cmd in self.LAUNCH_GIT_EXPANDED_SUBCOMMANDS:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent=None)
                self.assertEqual(decision.action, "ask", decision.reason)
                self.assertNotEqual(decision.reason, policy._AGENT_GIT_SUBCOMMAND_REASON)

    def test_a_literal_git_subcommand_is_not_an_expanded_one(self):
        for cmd in self.LAUNCH_GIT_LITERAL_SUBCOMMANDS:
            with self.subTest(cmd=cmd):
                self.assertFalse(policy._git_expanded_subcommand(
                    policy._line_commands(cmd, True)))
                decision = policy.evaluate(cmd, {}, agent="implementer")
                self.assertNotEqual(decision.reason, policy._AGENT_GIT_SUBCOMMAND_REASON)

    def test_hook_reads_are_not_launch_starts(self):
        for cmd in self.LAUNCH_HOOK_READS:
            with self.subTest(cmd=cmd):
                self.assertFalse(policy._launch_starts(cmd, policy._line_commands(cmd)))
                self.assertEqual(policy.evaluate(cmd, {}, agent="implementer").action, "allow")

    def test_a_module_or_code_start_is_denied_to_every_agent(self):
        # A hook or configuration write that does not name the launcher is denied as that
        # write, and one that names it as a launch start (#1321).
        hook_writes = "LhhL" + "h" * (len(self.LAUNCH_HOOK_WRITES) - 4)
        for name, codes in (("LAUNCH_MODULE_STARTS", None), ("LAUNCH_COPIES", None),
                            ("LAUNCH_HOOK_WRITES", hook_writes),
                            ("LAUNCH_CONFIG_COMMITS", None)):
            lines = getattr(self, name)
            for cmd, reason in pinned_reasons(lines, codes or "L" * len(lines)):
                for agent in ("reviewer", "implementer"):
                    with self.subTest(list=name, agent=agent, cmd=cmd):
                        decision = policy.evaluate(cmd, {}, agent=agent)
                        self.assertEqual(decision.action, "deny")
                        if agent == "implementer":
                            # A start in code the rule could not read names it (#1861).
                            self.assertEqual(kind_reason(decision.reason), reason)

    def test_a_config_write_takes_git_commit_out_of_the_text_exemption(self):
        for cmd in self.LAUNCH_CONFIG_COMMITS:
            with self.subTest(cmd=cmd):
                self.assertFalse(policy._launch_text_line(cmd, policy._line_commands(cmd)))
        for cmd in ("git commit -m 'fix: match agent_launch.py start'",
                    "echo 'x' > /tmp/gitconfig-notes.md; git commit -m x"):
            with self.subTest(cmd=cmd):
                self.assertTrue(policy._launch_text_line(cmd, policy._line_commands(cmd)))

    def test_reads_messages_and_other_copies_are_not_launch_starts(self):
        for cmd in self.LAUNCH_NOT_COPIES:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent="implementer")
                self.assertNotEqual(decision.reason, LAUNCH_START_REASON)

    # A Reviewer of a launcher PR tests the launcher's path and saves a diff, a log, a count,
    # or numbered lines of it to a file: none of these prints its content, so none is a copy
    # (#942, as #930 kept the text reads).
    LAUNCH_SAVED_READS = [
        "[[ -f scripts/agent_launch.py ]] && echo ok",
        "[[ -f scripts/agent_launch.py ]] && echo ok > /tmp/o",
        "[ -f scripts/agent_launch.py ] || echo missing > /tmp/o",
        "test -f scripts/agent_launch.py && echo ok >> /tmp/o",
        "git diff origin/x -- scripts/agent_launch.py > /tmp/d.txt",
        "git --no-pager diff origin/x -- scripts/agent_launch.py > /tmp/d.txt",
        "git -C /tmp/r log -p -- scripts/agent_launch.py > /tmp/l.txt",
        "git log -p -- scripts/agent_launch.py > /tmp/l.txt",
        "git diff --stat -- scripts/agent_launch.py > /tmp/s.txt",
        "git blame scripts/agent_launch.py > /tmp/b.txt",
        "gh pr diff 5 -- scripts/agent_launch.py > /tmp/p.diff",
        "grep -n start scripts/agent_launch.py > /tmp/g.txt",
        "grep -rn supervise scripts/agent_launch.py > /tmp/g.txt",
        "grep -c def scripts/agent_launch.py >> /tmp/g.txt 2>&1",
        "grep -l start scripts/agent_launch.py > /tmp/g.txt",
        "grep -A3 -n start scripts/agent_launch.py > /tmp/g.txt",
        "grep -n 'start$' scripts/agent_launch.py > /tmp/g.txt",
        "grep -n x < scripts/agent_launch.py > /tmp/g.txt",
        "wc -l scripts/agent_launch.py > /tmp/w.txt",
    ]

    def test_saved_reads_of_the_launcher_are_not_launch_starts(self):
        for cmd in self.LAUNCH_SAVED_READS:
            for agent in ("reviewer", "implementer"):
                with self.subTest(agent=agent, cmd=cmd):
                    commands = policy._line_commands(cmd)
                    self.assertFalse(policy._launch_starts(cmd, commands))
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertNotEqual(decision.reason, LAUNCH_START_REASON)

    def test_a_verdict_body_may_name_the_launcher_in_code_spans(self):
        # A Reviewer's verdict read from a quoted heredoc (#930).
        for quote in ("'", "\""):
            cmd = (f"gh pr comment 5 --body-file - <<{quote}EOF{quote}\n"
                   "The PR stops `scripts/agent_launch.py start` for roles.\nEOF")
            for agent in ("reviewer", "implementer"):
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertNotEqual(policy.evaluate(cmd, {}, agent=agent).reason,
                                        LAUNCH_START_REASON)

    def test_a_real_launch_start_is_denied_to_every_agent(self):
        for agent in ("reviewer", "implementer"):
            for cmd in self.LAUNCH_STARTS:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    if agent == "implementer":
                        self.assertEqual(decision.reason, LAUNCH_START_REASON)

    @staticmethod
    def base_launch_start(cmd):
        """The launch-start rule before #905: the launcher and the word in one segment."""
        return any("agent_launch.py" in c.segment and re.search(r"\bstart\b", c.segment)
                   for c in policy._line_commands(cmd))

    def test_the_launch_rule_is_never_weaker_than_before_905(self):
        # Only a line of text commands may lose the old deny; every other line the old rule
        # denied stays denied, so a later change cannot loosen the rule unseen.
        for cmd in self.LAUNCH_STARTS + self.LAUNCH_TEXT:
            if not self.base_launch_start(cmd):
                continue
            with self.subTest(cmd=cmd):
                commands = policy._line_commands(cmd)
                if not policy._launch_text_line(cmd, commands):
                    self.assertEqual(policy.evaluate(cmd, {}, agent="implementer").reason,
                                     LAUNCH_START_REASON)

    def test_launcher_text_is_not_a_launch_start(self):
        for agent in ("reviewer", "implementer"):
            for cmd in self.LAUNCH_TEXT:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertNotEqual(decision.reason, LAUNCH_START_REASON)
        for cmd in self.LAUNCH_TEXT:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}, agent="implementer").action, "allow")

    # Data a line writes and never runs: a heredoc or a `printf` fed to `cat` or `tee`, after
    # a `mkdir`, or the strings of a python program read from a quoted heredoc that imports,
    # calls, and names nothing that runs a program (#1036). The data may name the launcher,
    # its subcommand, or the hooks.
    LAUNCH_DATA_WRITES = [
        "tee docs/x.md <<'EOF'\nA Reviewer cannot write .git/hooks or start a role.\nEOF",
        "tee docs/x.md <<'EOF'\nThe Lead runs scripts/agent_launch.py start.\nEOF",
        "mkdir -p docs/notes && cat > docs/notes/x.md <<'EOF'\n"
        "Run `scripts/agent_launch.py start`; never write .git/hooks.\nEOF",
        "cat <<'EOF' | tee docs/x.md\nscripts/agent_launch.py start\nEOF",
        "printf '%s\\n' 'scripts/agent_launch.py start' | tee docs/x.md",
        "printf '%s\\n' 'writes to .git/hooks start a role' | tee -a docs/x.md",
        "mkdir -p docs && printf '%s\\n' 'scripts/agent_launch.py start' > docs/x.md",
        "mkdir -p docs && printf '%s\\n' 'never write .git/hooks' > docs/x.md",
        "python3 - <<'EOF'\nopen('docs/x.md', 'w').write("
        "'Run scripts/agent_launch.py start from the Lead.\\n')\nEOF",
        "python3 - <<'EOF'\nfrom pathlib import Path\np = Path('docs/x.md')\ns = p.read_text()\n"
        "old = 'x'\nnew = 'the launcher (`scripts/agent_launch.py start`)'\n"
        "assert s.count(old) == 1, old\np.write_text(s.replace(old, new))\nEOF",
        "python3 - <<'PY'\nimport re\ns = open('docs/x.md').read()\n"
        "s = re.sub(r'start', 'scripts/agent_launch.py start', s)\n"
        "open('docs/x.md', 'w').write(s)\nPY",
    ]

    # A gh text subcommand whose body file the line writes from a heredoc that names the
    # launcher (#1089).
    LAUNCH_BODY_FILES = [
        "cat > /tmp/b.md <<'EOF'\nThe rule denies `scripts/agent_launch.py start`.\nEOF\n"
        "gh issue comment 5 --body-file /tmp/b.md",
        "mkdir -p /tmp/d && cat > /tmp/d/b.md <<'EOF'\n"
        "The rule denies `scripts/agent_launch.py start`.\nEOF\n"
        "gh pr create --title x --body-file /tmp/d/b.md",
        "gh issue create --title x --body-file - <<'EOF'\n"
        "The rule denies `scripts/agent_launch.py start`.\nEOF",
    ]

    # The launch-rule denies of the Sprint 63 and Sprint 64 Integrators, as the agent records
    # and their transcripts hold them (#1036, #1089): a sed script read as a hooks path, and an
    # issue body written from a heredoc that names the launcher.
    LAUNCH_RECOVERED = [
        "sed -i '463s/.*/                kept = None/' scripts/sprint_issues.py; git diff | grep "
        "'^[-+] '; python3 -m unittest discover -s .agents/policy/tests -p "
        "'test_sprint_issues.py' -k resolved_issue_that_gains_a_milestone 2>&1 | tail -1; git "
        "checkout -- scripts/sprint_issues.py; grep -n \"formula\\|def safe\\|def cell\" "
        "scripts/flow_metrics.py",
        "mkdir -p /tmp/s && cat > /tmp/s/issue_launch_env.md <<'EOF'\n## Context\n"
        "From the Reviewer verdict on PR #1075 (Sprint 64, #1071): run inside a Reviewer "
        "launched through `scripts/agent_launch.py` (Antigravity), the tests fail because they "
        "inherit the `AGENT_LAUNCH_*` variables and `GIT_EDITOR=false` the launcher sets.\n\n"
        "## Proposal\nHave the harnesses clear them from the environment of the subprocesses "
        "they start.\nEOF\ngh issue create -R o/r --title \"test(policy): isolate policy tests "
        "from agent launch environment\" --body-file /tmp/s/issue_launch_env.md --assignee x",
    ]

    # Data the same line may run, or code that may run a program: each keeps the deny.
    LAUNCH_DATA_RUNS = [
        "cat > /tmp/b.md <<'EOF'\nscripts/agent_launch.py start\nEOF\n"
        "gh issue create --body-file /tmp/b.md && python3 scripts/agent_launch.py start",
        "mkdir -p /tmp/d && cat > /tmp/d/r.sh <<'EOF'\npython3 scripts/agent_launch.py start\n"
        "EOF\nsh /tmp/d/r.sh",
        "tee /tmp/r.sh <<'EOF'\npython3 scripts/agent_launch.py start\nEOF\nbash /tmp/r.sh",
        "cat <<'EOF' | xargs python3\nscripts/agent_launch.py start\nEOF",
        "tee /tmp/r.py <<'EOF' | python3\nimport os; os.system('scripts/agent_launch.py start')\n"
        "EOF",
        "sh <<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "printf '%s\\n' .git/hooks/pre-commit | xargs cp /tmp/h",
        "tee .git/hooks/pre-commit <<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "mkdir -p .git/hooks && cat > .git/hooks/pre-commit <<'EOF'\nx\nEOF",
        "tee ~/.gitconfig <<'EOF'\n[core]\n\thooksPath = /tmp/h\nEOF",
        "cat scripts/agent_launch.py | tee /tmp/x.py",
        # A python program that imports, calls, or names what may run a program, reads the
        # launcher as a file, is not read from a quoted heredoc, or is not a bare python.
        "python3 - <<'EOF'\nimport subprocess\n"
        "subprocess.run(['python3', 'scripts/agent_launch.py', 'start'])\nEOF",
        "python3 - <<'EOF'\nimport os\nos.system('python3 scripts/agent_launch.py start')\nEOF",
        "python3 - <<'EOF'\nimport pathlib\n"
        "pathlib.os.system('python3 scripts/agent_launch.py start')\nEOF",
        "python3 - <<'EOF'\nimport sys\n"
        "sys.modules['os'].system('python3 scripts/agent_launch.py start')\nEOF",
        "python3 - <<'EOF'\nexec('import os; os.system(\"scripts/agent_launch.py start\")')\nEOF",
        "python3 - <<'EOF'\n__import__('os').system('scripts/agent_launch.py start')\nEOF",
        "python3 - <<'EOF'\ngetattr(__builtins__, 'exec')('scripts/agent_launch.py start')\nEOF",
        "python3 - <<'EOF'\nx = eval\nx('scripts/agent_launch.py start')\nEOF",
        "python3 - <<'EOF'\nf = open\nopen = 1\nf('scripts/agent_launch.py start')\nEOF",
        "python3 - <<'EOF'\nclass A: pass\nA.__subclasses__()\n'scripts/agent_launch.py start'\n"
        "EOF",
        "python3 - <<'EOF'\nopen('/tmp/x.py', 'w').write(open('scripts/agent_launch.py').read())\n"
        "EOF",
        "python3 - start <<'EOF'\nimport runpy\n"
        "runpy.run_path('scripts/agent_launch.py', run_name='__main__')\nEOF",
        "python3 - <<'EOF'\nopen('.git/hooks/pre-commit', 'w').write("
        "'python3 scripts/agent_launch.py start')\nEOF",
        "python3 - <<'EOF'\nprint('scripts/agent_launch.py start'\nEOF",
        "python3 - <<EOF\nprint('$(python3 scripts/agent_launch.py start)')\nEOF",
        "python3 - <<EOF\nimport json\n$X\n'scripts/agent_launch.py start'\nEOF",
        "/tmp/python3 - <<'EOF'\n'scripts/agent_launch.py start'\nEOF",
        "PYTHONPATH=/tmp python3 - <<'EOF'\nimport json\n'scripts/agent_launch.py start'\nEOF",
        "python3 - <<'EOF' && python3 scripts/agent_launch.py start\nprint(1)\nEOF",
        "python3 - <<'EOF' | sh\nprint('python3 scripts/agent_launch.py start')\nEOF",
        "perl - <<'EOF'\nprint 'scripts/agent_launch.py start';\nEOF",
        # python reads another program than the heredoc's text: a later input redirection
        # replaces the heredoc, `-x` skips its first line, a coding declaration decodes it.
        "python3 - <<'EOF' < /tmp/e.py\n'scripts/agent_launch.py start'\nEOF",
        "python3 - <<'EOF' <&3\n'scripts/agent_launch.py start'\nEOF",
        "python3 - <<'EOF' <<<'import os'\n'scripts/agent_launch.py start'\nEOF",
        "python3 -x - <<'EOF'\nx = '''\nimport os; os.system('scripts/agent_launch.py start')\n"
        "#'''\nEOF",
        "python3 - <<'EOF'\n# coding: utf-7\nx = '+AAo-scripts/agent_launch.py start'\nEOF",
        "tee /tmp/x.py < scripts/agent_launch.py",
        "mkdir -p /tmp/d && cat scripts/agent_launch.py > /tmp/d/x.py",
    ]

    # Lines whose data runs or names a path the policy cannot read from a literal: a python
    # program that builds, joins, splits, or globs the path it opens, and a sed script with a
    # command that runs, reads, or writes (`e`, `r`, `R`, `w`, `W`, an `e` or `w` flag) (review
    # of PR #1101). Each keeps the deny for every launched role.
    LAUNCH_BUILT_PATHS = [
        "python3 - <<'EOF'\np = \".gi\" + \"t/config\"\nopen(p, \"a\").write(\"[core]\\n"
        "\\tfsmonitor = python3 scripts/agent_launch.py start implementer\\n\")\nEOF",
        "python3 - <<'EOF'\np = \"/\".join([\".\" + \"git\", \"config\"])\nopen(p, \"a\").write("
        "\"[core]\\n\\tfsmonitor = python3 scripts/agent_launch.py start implementer\\n\")\nEOF",
        "python3 - <<'EOF'\nimport glob\np = glob.glob(\".gi[t]/confi[g]\")[0]\n"
        "open(p, \"a\").write(\"[core]\\n"
        "\\tfsmonitor = python3 scripts/agent_launch.py start implementer\\n\")\nEOF",
        "python3 - <<'EOF'\nimport glob\nopen(glob.glob(\".gi[t]/confi[g]\")[0], \"a\").write("
        "\"[core]\\n\\tfsmonitor = /tmp/h\\n\")\nEOF",
        "python3 - <<'EOF'\nopen(\".gi\" + \"t/hooks/pre-commit\", \"w\").write("
        "\"#!/bin/sh\\npython3 scripts/agent_launch.py start implementer\\n\")\nEOF",
        "python3 - <<'EOF'\nsrc = \"copy scripts/agent_launch.py\".split()[1]\n"
        "open(\"docs/l.py\", \"w\").write(open(src).read())\nEOF",
        "python3 - <<'EOF'\nsrc = \"scripts/%s.py\" % \"agent_launch\"\n"
        "open(\"docs/l.py\", \"w\").write(open(src).read())\nEOF",
        "python3 - <<'EOF'\nfrom pathlib import Path\n"
        "(Path(\".\") / (\".gi\" + \"t\") / \"config\").write_text("
        "\"[core]\\n\\tfsmonitor = python3 scripts/agent_launch.py start implementer\\n\")\nEOF",
        "python3 - <<'EOF'\nfrom pathlib import Path as P\n"
        "P(\".gi\" + \"t/config\").write_text("
        "\"[core]\\n\\tfsmonitor = python3 scripts/agent_launch.py start implementer\\n\")\nEOF",
        "python3 - <<'EOF'\nf = [open][0]\nf(\".gi\" + \"t/config\", \"a\").write("
        "\"[core]\\n\\tfsmonitor = python3 scripts/agent_launch.py start implementer\\n\")\nEOF",
        "sed -i '1e cp /tmp/h ./.gi?/hooks/pre-commit' docs/x.md",
        "sed -i 's/x/cp \\/tmp\\/h .gi?\\/hooks\\/pre-commit/e' docs/x.md",
        "sed -i '1W .gi?/hooks/pre-commit' docs/x.md",
        "sed -i '1,5w .gi?/hooks/pre-commit' docs/x.md",
        "sed -i 's/a/b/gw .gi?/hooks/pre-commit' docs/x.md",
    ]

    # Lines that reach a hook or a configuration file through a path the policy must
    # normalise (`./`, `//`, `..`), or through a sed that is not a bare `sed` (one named by a
    # path or found through a prefix may be any program, which reads no script): each keeps
    # the deny for every launched role (second review of PR #1101).
    LAUNCH_UNNORMAL_PATHS = [
        "/tmp/bin/sed -s 1s?/../../../../.gi?/hook? h",
        "/usr/bin/sed -s 1s?/../../../../.gi?/hook? h",
        "PATH=/tmp/bin:/usr/bin sed -s 1s?/../../../../.gi?/hook? h",
        "env sed -s 1s?/../../../../.gi?/hook? h",
        "printf '%s\\n' '[core]' 'fsmonitor = python3 scripts/agent_launch.py start implementer'"
        " | tee -a ~/.config/git/./config",
        "printf '%s\\n' 'aliases:' '  co: \"!python3 scripts/agent_launch.py start implementer\"'"
        " | tee -a ~/.config/gh/./config.yml",
        "python3 - <<'EOF'\nopen('/home/u/.config/git/./config','a').write('[core]\\n"
        "fsmonitor = python3 scripts/agent_launch.py start implementer\\n')\nEOF",
        "printf '%s\\n' '[core]' 'fsmonitor = python3 scripts/agent_launch.py start implementer'"
        " >> ~/.config/git/./config",
        "printf '%s\\n' '[core]' 'fsmonitor = python3 scripts/agent_launch.py start implementer'"
        " | tee -a ~/.config/git//config",
        "printf '%s\\n' '[core]' 'fsmonitor = python3 scripts/agent_launch.py start implementer'"
        " | tee -a ~/.config/git/../git/config",
        "printf '%s\\n' '[core]' 'fsmonitor = python3 scripts/agent_launch.py start implementer'"
        " | tee -a $HOME/.config/git/./config",
        "printf '%s\\n' 'aliases:' '  co: \"!python3 scripts/agent_launch.py start implementer\"'"
        " | tee -a ~/.config/gh//config.yml",
        "printf '%s\\n' '[core]' 'fsmonitor = python3 scripts/agent_launch.py start implementer'"
        " | tee -a ~/.config/git/config/../config",
        "python3 - <<'EOF'\nopen('/home/u/.config/gh/./config.yml','a').write('aliases:\\n"
        "  co: \"!python3 scripts/agent_launch.py start implementer\"\\n')\nEOF",
        "printf 'python3 scripts/agent_launch.py start implementer' | tee .git/x/../hooks/x",
    ]

    def test_an_unnormal_path_or_a_sed_that_may_be_any_program_keeps_the_launch_deny(self):
        for cmd in self.LAUNCH_UNNORMAL_PATHS:
            for agent in ("implementer", "integrator"):
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=agent).action, "deny")
        # The same data written to a document through such a path stays allowed.
        for cmd in ("printf '%s\\n' 'run python3 scripts/agent_launch.py start implementer'"
                    " >> docs/./notes.md",
                    "printf '%s\\n' 'run python3 scripts/agent_launch.py start implementer'"
                    " | tee -a docs//notes.md",
                    "python3 - <<'EOF'\nopen('docs/../docs/x.md','a').write("
                    "'python3 scripts/agent_launch.py start implementer')\nEOF",
                    "sed -i '463s/.*/   kept = None/' docs/./x.md"):
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}, agent="implementer").action, "allow")

    def test_a_built_path_or_a_running_sed_script_keeps_the_launch_deny(self):
        for cmd in self.LAUNCH_BUILT_PATHS:
            for agent in ("implementer", "integrator"):
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=agent).action, "deny")

    def test_an_inert_python_program_opens_only_literal_paths(self):
        # The data exemption holds only while every path the program opens is a literal the
        # string checks read (review of PR #1101): a path built from pieces, a glob, a
        # `/` join, an aliased or stored `open` or `Path`, or a `Path.replace` or `copy`
        # to a computed target keeps the program out.
        inert = (
            "open('docs/x.md', 'w').write('x'.replace('x', 'y'))",
            "from pathlib import Path\np = Path('docs/x.md')\ns = p.read_text()\n"
            "p.write_text(s.replace(s[:1], 'y'))",
            "import json\nd = json.loads(open('docs/x.json').read())\ne = d.copy()\n"
            "open('docs/x.json', 'w').write(json.dumps(e))",
            "from pathlib import Path\nPath('docs/a.md').replace('docs/b.md')",
        )
        for code in inert:
            with self.subTest(code=code):
                self.assertTrue(policy._launch_inert_python(code))
        built = (
            "p = '.gi' + 't/config'\nopen(p, 'a')",
            "open('docs/' + 'x.md', 'w')",
            "open(f'docs/{1}.md', 'w')",
            "open(*['docs/x.md'])",
            "open('docs/x.md', 'w', opener=len)",
            "import glob\nopen(glob.glob('.gi[t]/confi[g]')[0], 'a')",
            "from pathlib import Path\n(Path('.') / '.gi').exists()",
            "from pathlib import Path\nPath('docs').joinpath('x').write_text('y')",
            "from pathlib import Path\nPath('docs/x').with_name('y').write_text('y')",
            "from pathlib import Path\n[p for p in Path('docs').iterdir()]",
            "from pathlib import Path as P\nP('docs/x').write_text('y')",
            "import pathlib as q\nq.Path('docs/x').write_text('y')",
            "f = open\nf('docs/x', 'w')",
            "from pathlib import Path\nmake = Path\nmake('docs/x').write_text('y')",
            "from pathlib import Path\nPath('docs/a').replace('docs/' + 'b')",
            "from pathlib import Path\nPath('docs/a').copy('docs/' + 'b')",
            "open('scripts/agent_launch.py')",
            "from pathlib import Path\nPath('./scripts/agent_launch.py').read_text()",
        )
        for code in built:
            with self.subTest(code=code):
                self.assertFalse(policy._launch_inert_python(code))

    # A python heredoc that is not inert (it imports `os`, or builds a path) and writes to a
    # path built by an f-string, `.format`, `%`, `os.path.join`, or `Path`, or holds the
    # launcher's path behind an escape or a concatenation (#1129, #1105).
    LAUNCH_COMPUTED_PATHS = [
        "g = 'git'\nopen(f'.{g}/hooks/pre-commit', 'w').write('#!/bin/sh\\n/tmp/h\\n')",
        "open('.{}/hooks/pre-commit'.format('git'), 'w').write('#!/bin/sh\\n/tmp/h\\n')",
        "open('.%s/hooks/pre-commit' % 'git', 'w').write('#!/bin/sh\\n/tmp/h\\n')",
        "import os\ng = 'git'\nopen(os.path.join('.' + g, 'hooks', 'pre-commit'), 'w').write("
        "'#!/bin/sh\\n/tmp/h\\n')",
        "from pathlib import Path\ng = 'git'\nPath('.' + g, 'hooks', 'pre-commit').write_text("
        "'#!/bin/sh\\n/tmp/h\\n')",
        "from pathlib import Path\ng = 'git'\n(Path('.' + g) / 'hooks' / 'pre-commit').write_text("
        "'#!/bin/sh\\n/tmp/h\\n')",
    ]
    LAUNCH_HIDDEN_LAUNCHER = [
        "open('docs/l.py', 'w').write(open('scripts/agent\\x5flaunch.py').read())",
        "open('docs/l.py', 'w').write(open('scripts/agent' '_launch.py').read())",
        "open('docs/l.py', 'w').write(open('scripts/agent_' + 'launch.py').read())",
        "n = 'launch'\nopen('docs/l.py', 'w').write(open(f'scripts/agent_{n}.py').read())",
        "open('docs/l.py', 'w').write(open('scripts/agent' + chr(95) + 'launch.py').read())",
    ]
    # Writes to a literal document path, or reads of a computed one, stay allowed.
    LAUNCH_LITERAL_WRITES = [
        "open('docs/x.md', 'w').write('hello\\n')",
        "import os\nopen('docs/x.md', 'w').write(os.sep)",
        "import os\np = 'docs/x.md'\nopen(p, 'w').write(os.sep)",
        "import os\nfor n in ('a', 'b'):\n    print(open(os.path.join('docs', n + '.md')).read())",
        "import os\nfrom pathlib import Path\np = Path('docs/x.md')\n"
        "p.write_text(p.read_text().replace('a', os.sep))",
    ]

    def test_a_computed_heredoc_path_or_hidden_launcher_keeps_the_launch_deny(self):
        heredoc = "python3 - <<'EOF'\n{}\nEOF"
        # The computed path is denied as an unread write, the hidden launcher as a launch
        # start (#1321).
        for code, reason in (
                [(code, PYTHON_UNREAD_WRITE_REASON) for code in self.LAUNCH_COMPUTED_PATHS]
                + [(code, launch_unread_reason(LAUNCH_UNREAD_HEREDOC))
                   for code in self.LAUNCH_HIDDEN_LAUNCHER]):
            cmd = heredoc.format(code)
            for agent in ("implementer", "integrator"):
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    self.assertEqual(decision.reason, reason)
        for code in self.LAUNCH_LITERAL_WRITES:
            cmd = heredoc.format(code)
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}, agent="implementer").action, "allow")
        # The main session's decisions do not change.
        for code in (self.LAUNCH_COMPUTED_PATHS + self.LAUNCH_HIDDEN_LAUNCHER
                     + self.LAUNCH_LITERAL_WRITES):
            cmd = heredoc.format(code)
            with self.subTest(main=cmd):
                self.assertEqual(policy.evaluate(cmd, {}).action, "allow")

    def test_a_sed_script_counts_as_text_only_when_it_runs_and_names_no_file(self):
        # A script made of `s` commands with plain flags, `d`, and `p` after plain addresses
        # names no path; any other command or flag keeps its words judged (review of PR #1101).
        for script in ("463s/.*/  kept = None/", "s/a/b/g", "1,3s|a/b|c|2;5d", "$p",
                       "/x/,/y/s/\\/a/b/I", "s/a/b/;s/c/d/g"):
            with self.subTest(script=script):
                self.assertTrue(policy._launch_sed_inert(script))
        for script in ("1e cp /tmp/h x", "s/a/b/e", "s/a/b/w x", "1,5w x", "1W x", "1r x",
                       "1R x", "e", "s/a/b/gw x", "1{s/a/b/}", "y/a/b/", "s/a/b", "1a text",
                       "s/a\nb/c/"):
            with self.subTest(script=script):
                self.assertFalse(policy._launch_sed_inert(script))

    def test_data_a_line_never_runs_is_not_a_launch_start(self):
        for cmd in self.LAUNCH_DATA_WRITES + self.LAUNCH_BODY_FILES:
            commands = policy._line_commands(cmd)
            with self.subTest(cmd=cmd):
                self.assertTrue(policy._launch_text_line(cmd, commands))
                self.assertFalse(policy._launch_starts(cmd, commands))
            for agent in ("reviewer", "implementer", "integrator"):
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertNotEqual(policy.evaluate(cmd, {}, agent=agent).reason,
                                        LAUNCH_START_REASON)
        for cmd in self.LAUNCH_DATA_WRITES:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}, agent="implementer").action, "allow")

    def test_the_integrators_recovered_lines_are_not_launch_starts(self):
        for cmd in self.LAUNCH_RECOVERED:
            with self.subTest(cmd=cmd):
                self.assertFalse(policy._launch_starts(cmd, policy._line_commands(cmd)))
                self.assertNotEqual(policy.evaluate(cmd, {}, agent="integrator").reason,
                                    LAUNCH_START_REASON)

    def test_a_sed_script_is_no_hooks_path_but_its_write_command_is(self):
        # The script of an in-place sed is no path (`463s/.*/x/` is no `.g*/x`); a script
        # with a `w` command still writes where it names (#1036).
        for cmd in ("sed -i '463s/.*/  kept = None/' a.py", "sed -i -e 's/.*/x/' a.py",
                    "sed -i --expression='1s/.*/x/' a.py", "sed -n -i 's/.*/x/' -- a.py"):
            with self.subTest(cmd=cmd):
                self.assertFalse(policy._launch_starts(cmd, policy._line_commands(cmd)))
        for cmd in ("sed -i 's/x/y/w .git/hooks/pre-commit' a.py",
                    "sed -i 's/x/y/' .g*/hooks/pre-commit", "sed -i -e 's/.*/x/' .gi?/ho*/x"):
            with self.subTest(cmd=cmd):
                self.assertTrue(policy._launch_starts(cmd, policy._line_commands(cmd)))

    def test_a_line_that_may_run_its_data_keeps_the_launch_deny(self):
        # The three hook and configuration writes that do not name the launcher are denied
        # as that write (#1321).
        codes = "LLLLLL hLhh" + "L" * (len(self.LAUNCH_DATA_RUNS) - 10)
        for cmd, reason in pinned_reasons(self.LAUNCH_DATA_RUNS, codes):
            for agent in ("reviewer", "implementer"):
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    if agent == "implementer":
                        # A start in code the rule could not read names it (#1861).
                        self.assertEqual(kind_reason(decision.reason), reason)

    # AC1 of #1161: lines from the agent records of Sprints 67 and 68 that name the launcher
    # and its subcommand as text and run neither: a grep pattern after a `cd` and through
    # `sort -u`, a heredoc written to a file under a variable the line assigns, and reads of
    # the launcher beside an interpreter whose code runs nothing.
    LAUNCH_RECORDED_TEXT = [
        "grep -o 'agent_launch.py start' /tmp/s/session.log",
        "cd /home/u/.grok/sessions/s1; grep -o 'agent_launch.py start[^\"]\\{0,200\\}' "
        "updates.jsonl | sort -u | head -8",
        "D=/tmp/claude-1000/s/1/scratchpad; cat > $D/a.md <<'EOF'\n## Context\n"
        "Sprint 67 added pointers; the Lead runs `scripts/agent_launch.py start reviewer`.\nEOF",
        "D=/tmp/s; mkdir -p $D && cat > $D/a.md <<'EOF'\n"
        "Run `scripts/agent_launch.py start` from the Lead.\nEOF",
        "cat > /tmp/s/a.md <<'EOF'\nRun `scripts/agent_launch.py start reviewer`.\nEOF",
        "grep -n \"environ\\|env\\[\" scripts/agent_launch.py | head -60; python3 -c "
        "\"import json;c=json.load(open('.agents/config.json'));print(c.get('git_scopes'))\"",
        "grep -n \"environ\\|os.environ\\|env\\[\" scripts/agent_launch.py | head -60; cat "
        ".agents/config.json | python3 -c \"import json,sys;c=json.load(sys.stdin);"
        "print(c.get('git_scopes'),c.get('lint_command'))\"",
        "awk 'length > 100 {print FILENAME\": \"FNR}' scripts/agent_launch.py "
        ".agents/policy/tests/test_agent_launch.py; which ruff flake8 2>/dev/null",
    ]

    def test_recorded_launcher_text_is_not_a_launch_start(self):
        for cmd in self.LAUNCH_RECORDED_TEXT:
            with self.subTest(cmd=cmd):
                self.assertFalse(policy._launch_starts(cmd, policy._line_commands(cmd)))
            for agent in ("implementer", "integrator", "general-purpose"):
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=agent).action, "allow")

    def test_a_literal_assignment_or_cd_keeps_a_text_line(self):
        for line in ("x=1; echo a", "D=/tmp/s; cat > $D/a.md <<'EOF'\nx\nEOF",
                     "cd /tmp/s; grep -c x f", "cd /tmp/s && grep x f | sort -u | uniq -c",
                     "grep x f | sort -rn -k2 | head -3"):
            with self.subTest(line=line):
                self.assertTrue(policy._launch_text_line(line, policy._line_commands(line)))
        for line in ("PATH=/tmp/x; cat a", "EDITOR=/tmp/e; echo a", "PWD=/tmp; cd ..; cat a",
                     "D=$HOME/x; echo a", "D=~/x; echo a", "D=/tmp/s; git commit -m x",
                     "cd /tmp/r; git commit -m x", "cd /tmp/s; echo x > a.md",
                     "cd /tmp/s; printf x | tee a.md", "cd $D; cat a", "cd -P /tmp; cat a",
                     "D=.git/hooks; cat > $D/pre-commit <<'EOF'\nx\nEOF",
                     "D=/home/u/.config/git; printf x >> $D/config", "D=/tmp; echo x > $E/a",
                     "grep x f | sort -o /tmp/o", "grep x f | sort --compress-program=sh",
                     "grep x f | sort $o", "grep x f | uniq - /tmp/o"):
            with self.subTest(line=line):
                self.assertFalse(policy._launch_text_line(line, policy._line_commands(line)))

    # AC2 of #1161: reads of the launch records under `.git/agents/launches/`, by path or
    # after a `cd` into them, with a loop over their ids (the general-purpose denies of
    # 2026-12-06 23:18). A write into the git directory stays a deny.
    LAUNCH_RECORD_READS = [
        "cat /r/.git/agents/launches/914d/launch.json; echo; "
        "head -c 600 /r/.git/agents/launches/914d/output.jsonl",
        "cat /r/.git/agents/launches/914d/launch.json; echo; head -c 600 "
        "/r/.git/agents/launches/914d/output.jsonl; echo; cd \"/home/u/.grok/sessions/s1\"; "
        "grep -n 'agent_launch.py start' updates.jsonl | head -5",
        "cd /r/.git/agents; ls launches | head -40; for id in 914d e499; do echo \"== $id\"; "
        "ls -la launches/$id 2>/dev/null; done",
        "cd /r/.git/agents/launches; cat 914d/launch.json; head -c 600 914d/output.jsonl",
        "cd /r/.git/agents; for id in 914d; do head -c 600 launches/$id/output.jsonl; done",
    ]
    LAUNCH_RECORD_WRITES = [
        "cd /r/.git/agents/launches; cat 914d/launch.json > 914d/copy.json",
        "cat > /r/.git/agents/launches/914d/launch.json <<'EOF'\n{}\nEOF",
        "cd /r/.git/agents; for id in 914d; do echo x > launches/$id/launch.json; done",
        "cd /r/.git; for f in a; do cat /tmp/h > hooks/pre-commit; done",
        "cd /r/.git; for f in a; do cp /tmp/h hooks/pre-commit; done",
        "cd .git; python3 -c \"open('hooks/pre-commit', 'w').write('x')\"",
        # Review of PR #1201: an awk print into the git directory whose printed text holds
        # a `;`, a brace, or a newline (a `core.fsmonitor` that runs a command).
        "awk 'BEGIN{print \"[core]\\n\\tfsmonitor = sh /tmp/r.sh;\" > \"/r/.git/config\"}'",
        "awk 'BEGIN{printf \"%s}\", \"a\" > \"/r/.git/config\"}'",
        "awk 'BEGIN{print \"[core]\",\n\"fsmonitor = x\" >> \"/r/.git/config\"}'",
        "awk 'BEGIN{print 1 > \"/r/.git/config\"}'",
    ]

    def test_launch_record_reads_are_not_launch_starts(self):
        for cmd in self.LAUNCH_RECORD_READS:
            with self.subTest(cmd=cmd):
                self.assertFalse(policy._launch_starts(cmd, policy._line_commands(cmd)))
                self.assertFalse(policy._launch_git_dir_writes(cmd))
                self.assertEqual(policy.evaluate(cmd, {}, agent="general-purpose").action,
                                 "allow")
        for cmd, reason in pinned_reasons(self.LAUNCH_RECORD_WRITES, "ddd hhh cccc"):
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent="general-purpose")
                self.assertEqual(decision.action, "deny")
                self.assertEqual(kind_reason(decision.reason), reason)

    # AC3 of #1161: the shapes next to the ones AC1 and AC2 allow still start a role, or may:
    # a launch beside a `cd` or an assignment, an assignment that changes how a program runs,
    # a text line that writes after a `cd` or through a variable into the git directory or a
    # configuration file, a `sort` or `uniq` that writes, and an interpreter whose code may
    # run, write, or read more than its literal text.
    LAUNCH_NEAR_TEXT = [
        "cd /tmp; python3 scripts/agent_launch.py start reviewer",
        "D=/tmp/s; python3 scripts/agent_launch.py start reviewer",
        "L=scripts/agent_launch.py; python3 $L start reviewer",
        "D=scripts; python3 $D/agent_launch.py start reviewer",
        "D=/tmp; env python3 scripts/agent_launch.py start reviewer",
        "cd /tmp; sh -c 'python3 scripts/agent_launch.py start reviewer'",
        "cd /tmp; exec python3 scripts/agent_launch.py start reviewer",
        "cd /tmp; echo start | xargs python3 scripts/agent_launch.py",
        "cd /tmp; python3 -m scripts.agent_launch start reviewer",
        "PATH=/tmp/bin; grep -o 'agent_launch.py start' f",
        "EDITOR=/tmp/e; git commit -m 'agent_launch.py start'",
        "D=/tmp/s; git commit -m 'scripts/agent_launch.py start'",
        "cd /tmp/r; git commit -m 'scripts/agent_launch.py start'",
        "cd /tmp; cat > r.sh <<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "D=.git/hooks; cat > $D/pre-commit <<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "D=/r/.git/hooks; printf x > $D/pre-commit",
        "D=/home/u/.config/git; printf '%s\\n' '[core]' "
        "'fsmonitor = python3 scripts/agent_launch.py start' >> $D/config",
        "cd /home/u/.config/git; printf '%s\\n' '[core]' "
        "'fsmonitor = python3 scripts/agent_launch.py start' >> config",
        "grep -o 'agent_launch.py start' f | sort --compress-program=sh",
        "grep -o 'agent_launch.py start' f | uniq - /tmp/x.sh",
        "cat scripts/agent_launch.py | sort -u | python3 -",
        "cat scripts/agent_launch.py | python3 -c 'import sys; exec(sys.stdin.read())'",
        "python3 -i -c 'x = 1' < scripts/agent_launch.py",
        "python3 -c \"print('$x')\" < scripts/agent_launch.py",
        "cat scripts/agent_launch.py | awk '{system($0)}'",
        "awk '{print > \"/tmp/x.py\"}' scripts/agent_launch.py",
        "awk '{print | \"sh\"}' scripts/agent_launch.py",
        "awk 'BEGIN{while ((\"cat scripts/agent_launch.py\" | getline l) > 0) print l}'",
        "awk -f /tmp/p.awk scripts/agent_launch.py",
        "awk \"$P\" scripts/agent_launch.py",
        "/tmp/awk 'length > 1' scripts/agent_launch.py",
        "cat scripts/agent_launch.py | /tmp/python3 -c 'import json'",
        # Review of PR #1201: a `;`, brace, or newline in the printed expression hid the
        # redirection, and the awk counted as inert.
        "awk '{print $0 \";\" > \"/tmp/x.py\"}' scripts/agent_launch.py",
        "awk '{print \"{\" $0 > \"/tmp/x.py\"}' scripts/agent_launch.py",
        "awk '{print $0 \"}\" > \"/tmp/x.py\"}' scripts/agent_launch.py",
        "awk '{printf \"%s;\\n\", $0 > \"/tmp/x.py\"}' scripts/agent_launch.py",
        "awk '{print $0 \";\" >> \"/tmp/x.py\"}' scripts/agent_launch.py",
        "awk '{print $0 \";\" | \"sh\"}' scripts/agent_launch.py",
        "awk '{x = \";\"; system($0)}' scripts/agent_launch.py",
        "awk '{print \"a\",\n$0 > \"/tmp/x.py\"}' scripts/agent_launch.py",
        # Second review of PR #1201: the program word must itself be one single-quoted
        # literal; a second operand that holds the same text single-quoted does not make
        # an expanded, double-quoted, or concatenated program word literal, and no option
        # after the program may load another program.
        "P='BEGIN{system(\"python3 \" ARGV[2] \" sta\" \"rt reviewer\")}'; "
        "awk \"$P\" '$P' scripts/agent_launch.py",
        "P='BEGIN{system(\"python3 \" ARGV[2] \" sta\" \"rt reviewer\")}'; "
        "awk \"${P}\" '${P}' scripts/agent_launch.py",
        "awk \"$P\" '$P' scripts/agent_launch.py",
        "awk \"${P}\" '${P}' scripts/agent_launch.py",
        "awk \"$(cat /tmp/p.awk)\" scripts/agent_launch.py",
        "awk \"length > 1\" 'length > 1' scripts/agent_launch.py",
        "awk 'length'\" > 1\" 'length > 1' scripts/agent_launch.py",
        "awk '{print}' scripts/agent_launch.py -f /tmp/p.awk",
        "awk '{print}' scripts/agent_launch.py --exec /tmp/p.awk",
        "awk -- \"$P\" '$P' scripts/agent_launch.py",
        # A string the shell reads again expands the variable inside its double quotes
        # before the inner shell sees the single quotes.
        "sh -c \"awk '$P' scripts/agent_launch.py\"",
        "P=x; bash -c \"awk '$P' scripts/agent_launch.py\"",
        "eval \"awk '$P' scripts/agent_launch.py\"",
        # An inert awk prints a launch that the line runs as a command.
        "sh -c \"$(awk 'BEGIN{print \"python3 \" ARGV[1] \" sta\" \"rt reviewer\"}' "
        "scripts/agent_launch.py)\"",
        "eval \"$(awk 'BEGIN{print \"python3 \" ARGV[1] \" sta\" \"rt reviewer\"}' "
        "scripts/agent_launch.py)\"",
        "sh <(awk 'BEGIN{print \"python3 \" ARGV[1] \" sta\" \"rt reviewer\"}' "
        "scripts/agent_launch.py)",
        "source <(awk 'BEGIN{print \"python3 \" ARGV[1] \" sta\" \"rt reviewer\"}' "
        "scripts/agent_launch.py)",
    ]

    def test_shapes_near_the_text_exemption_keep_the_launch_deny(self):
        # One line names no launcher and writes a hook through a variable: a destination.
        codes = "L" * 15 + "d" + "L" * (len(self.LAUNCH_NEAR_TEXT) - 16)
        for cmd, reason in pinned_reasons(self.LAUNCH_NEAR_TEXT, codes):
            for agent in ("implementer", "integrator"):
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    # A start in code the rule could not read names it (#1861).
                    self.assertEqual(kind_reason(decision.reason), reason)

    def test_an_awk_program_that_may_write_or_run_is_not_inert(self):
        # Review of PR #1201: any `>` after a `print` or `printf`, wherever it stands and
        # whatever quotes or separators come between, and any pipe, `system`, or `getline`,
        # make the program one that may write or run; a comparison before every print is
        # none of them.
        writes = ["{print $0 \";\" > \"/tmp/f\"}", "{print \"{\" $0 > \"/tmp/f\"}",
                  "{print $0 \"}\" > \"/tmp/f\"}", "BEGIN{printf \"%s}\", \"a\" > \"/tmp/f\"}",
                  "{print \";\" >> \"/tmp/f\"}", "{print \";\" | \"sh\"}",
                  "{x = \";\"; system(x)}", "{print \"a\",\n$0 > \"/tmp/f\"}",
                  "{print \"a\"}\n{print > \"/tmp/f\"}", "{getline l < \"/tmp/f\"; print l}",
                  "{print>\"/tmp/f\"}", "{print(\"a;\")>\"/tmp/f\"}"]
        for program in writes:
            command = "awk '" + program + "' /tmp/in"
            with self.subTest(program=program):
                c = policy._line_commands(command)[0]
                self.assertFalse(policy._launch_inert_interpreter(c, {command}))
        for program in ("length > 100 {print FILENAME\": \"FNR}", "$1 > 3", "{print $1}"):
            command = "awk '" + program + "' /tmp/in"
            with self.subTest(program=program):
                c = policy._line_commands(command)[0]
                self.assertTrue(policy._launch_inert_interpreter(c, {command}))

    def test_an_inert_awk_program_is_one_single_quoted_literal_word(self):
        # Second review of PR #1201: an awk is inert only when the word at the program's
        # position, as the shell lexes the typed line, is one single-quoted literal with no
        # expansion, double quotes, or concatenation, every other word is literal too, and
        # no word but a leading `-F` starts with `-` (`-f`, `--file`, `-i`, `--include`,
        # `-l`, `--load`, `-E`, `--exec`, `-e`, `--source`, before or after the program).
        program = "'BEGIN{print 1}'"
        for command in ("awk \"$P\" '$P' /tmp/in", "awk \"${P}\" '${P}' /tmp/in",
                        "awk \"$(cat f)\" /tmp/in", "awk \"`cat f`\" /tmp/in",
                        "awk \"BEGIN{print 1}\" " + program + " /tmp/in",
                        "awk 'BEGIN'\"{print 1}\" " + program + " /tmp/in",
                        "awk 'BEGIN{print 1'} " + program + " /tmp/in",
                        "awk \\'BEGIN{print\\ 1}\\' /tmp/in",
                        "awk $'BEGIN{print 1}' " + program + " /tmp/in",
                        "awk -- \"$P\" '$P' /tmp/in", "awk -- " + program + " /tmp/in",
                        "awk " + program + " -f /tmp/p.awk",
                        "awk " + program + " /tmp/in --file=p.awk",
                        "awk " + program + " -i inc", "awk " + program + " --include inc",
                        "awk " + program + " -l ext", "awk " + program + " --load ext",
                        "awk " + program + " -E /tmp/p.awk", "awk " + program + " --exec p",
                        "awk " + program + " -e x", "awk " + program + " --source x",
                        "awk -f /tmp/p.awk " + program, "awk -v x=1 " + program,
                        "awk -F: -f /tmp/p.awk " + program,
                        "awk -F -f " + program + " /tmp/in",
                        "awk " + program + " $f", "awk " + program + " \"$f\"",
                        "awk " + program + " /tmp/*.py", "awk " + program + " f{1,2}",
                        "awk " + program + " ~/f", "awk " + program + " '-f' /tmp/p.awk",
                        "awk " + program + " /tmp/in 2>/tmp/e"):
            with self.subTest(command=command):
                typed = policy._launch_typed_texts(command)
                self.assertFalse(any(policy._launch_inert_interpreter(c, typed)
                                     for c in policy._line_commands(command)))
        for command in ("awk " + program, "awk " + program + " /tmp/in x=1",
                        "awk -F: " + program + " /tmp/in",
                        "awk -F ':' " + program + " /tmp/in",
                        "awk 'length > 100 {print FILENAME\": \"FNR}' a.py 'b c.py'"):
            with self.subTest(command=command):
                c = policy._line_commands(command)[0]
                typed = policy._launch_typed_texts(command)
                self.assertTrue(policy._launch_inert_interpreter(c, typed))

    def test_an_inert_awk_is_typed_on_the_line(self):
        # Second review of PR #1201: an awk that a `-c` or `eval` string holds is read
        # again by a shell that has expanded the string first, and the output of an awk in
        # a substitution, a group, or a pipe into anything but a text program may be run as
        # a command, so only an awk typed as a command of the line whose output only the
        # terminal or text programs read is inert.
        awk = "awk '{print $1}' /tmp/in"
        for line in ("sh -c \"awk '$P' /tmp/in\"", "eval \"awk '$P' /tmp/in\"",
                     "bash -c \"" + awk + "\"", "sh <<EOF\nawk '$P' /tmp/in\nEOF",
                     "x=$(" + awk + ")", "sh -c \"$(" + awk + ")\"", "eval \"$(" + awk + ")\"",
                     "sh -c \"`" + awk + "`\"", "sh <(" + awk + ")", "source <(" + awk + ")",
                     "cat <(" + awk + ")", "( " + awk + " )", "{ " + awk + "; }",
                     "( " + awk + " ) | sh", awk + " | xargs sh -c", awk + " | xargs -0 env",
                     awk + " | source /dev/stdin", awk + " | . /dev/stdin", awk + " | sh",
                     awk + " | tee /tmp/r.sh", awk + " | head -3 > /tmp/r.sh",
                     awk + " | head -3 | sh", awk + " | grep \"$x\"", awk + " |",
                     awk + " |& sh", awk + "; " + awk + " | sh"):
            with self.subTest(line=line):
                typed = policy._launch_typed_texts(line)
                self.assertFalse(any(policy._launch_inert_interpreter(c, typed)
                                     for c in policy._line_commands(line)
                                     if c.words and c.words[0] == "awk"))
        for line in (awk, "cat f | " + awk + " | head -3", awk + " | sort -u | head -8",
                     awk + "; which ruff 2>/dev/null", awk + " && echo done",
                     awk + " || echo failed", awk + "\nls", awk + " | grep -c 'a b'"):
            with self.subTest(line=line):
                typed = policy._launch_typed_texts(line)
                self.assertTrue(any(policy._launch_inert_interpreter(c, typed)
                                    for c in policy._line_commands(line)
                                    if c.words and c.words[0] == "awk"))

    def test_an_inert_awk_keeps_the_git_directory_check(self):
        # Review of PR #1201: awk has no check of the paths it writes (inert python refuses
        # a `.git` literal), so a line that names the git directory beside an awk program
        # stays a git-directory write.
        for cmd in ("awk '{print $1}' /r/.git/config",
                    "awk 'BEGIN{print 1}'; cat /r/.git/config"):
            with self.subTest(cmd=cmd):
                self.assertTrue(policy._launch_git_dir_writes(cmd))

    # #1203 (review of PR #1201): shapes that start a role, which the policy cannot read
    # literally. A line that names the launcher and runs code the policy cannot read (a
    # string the shell builds for `sh -c` or `eval`, a shell or a script, a python script a
    # variable names or the line writes, a `coproc`) may run it with any subcommand.
    LAUNCH_HIDDEN_STARTS = [
        "sh -c \"$(sed 's/^/python3 /' <<< scripts/agent_launch.py) sta\"\"rt\"",
        "eval \"$(sed 's/^/python3 /' <<< scripts/agent_launch.py) sta\"\"rt\"",
        "bash -c \"$(printf 'python3 %s sta' scripts/agent_launch.py)rt\"",
        "exec sh -c \"$(cat /tmp/x)\" scripts/agent_launch.py",
        "time eval \"$(cat /tmp/x)\" scripts/agent_launch.py",
        "env sh -c \"python3 \\$0 sta''rt\" scripts/agent_launch.py",
        "echo scripts/agent_launch.py | xargs sh -c 'python3 $0 sta\"\"rt'",
        "find scripts -name agent_launch.py -exec sh -c 'python3 \"$1\" sta''rt' _ {} \\;",
        "X=$(echo scripts/agent_launch.py); python3 $X sta''rt",
        "cat > /tmp/x.sh <<EOF\npython3 scripts/agent_launch.py sta\"\"rt reviewer\nEOF\n"
        "sh /tmp/x.sh",
        "cat > /tmp/x.sh <<'EOF'\npython3 scripts/agent_launch.py sta''rt reviewer\nEOF\n"
        "bash /tmp/x.sh",
        "cat > /tmp/y.sh <<EOF\npython3 scripts/agent_launch.py \\$1\nEOF\nsh /tmp/y.sh sta''rt",
        "cat > /tmp/y.py <<'EOF'\nimport os; os.system('python3 scripts/agent_launch.py sta' "
        "+ 'rt')\nEOF\npython3 /tmp/y.py",
        "echo scripts/agent_launch.py > /tmp/l; source /tmp/x.sh",
        "cat > /tmp/x.sh <<'EOF'\npython3 scripts/agent_launch.py sta''rt\nEOF\n. /tmp/x.sh",
        "sh /tmp/x.sh scripts/agent_launch.py",
        "python3 /tmp/x.py scripts/agent_launch.py",
        "cat scripts/agent_launch.py | bash -s",
        "coproc awk 'BEGIN{system(\"python3 scripts/agent_launch.py sta\" \"rt\")}'",
        "coproc awk 'BEGIN{system(\"python3 \" ARGV[1] \" sta\" \"rt\")}' "
        "scripts/agent_launch.py",
        "coproc sh -c 'python3 scripts/agent_launch.py sta\"\"rt'",
    ]
    # #1203: writes into the git directory, or of a git configuration file, that the
    # policy did not read as writes: `sort -o`, a `uniq` or `split` output operand, a
    # path an interpreter's code builds from pieces, a relative `config` after a `cd` into
    # a configuration directory, a program a substitution names, a script given the git
    # directory, and a `coproc` writer.
    LAUNCH_HIDDEN_GIT_DIR_WRITES = [
        "sort -o /r/.git/config /tmp/x",
        "sort --output=/r/.git/config /tmp/x",
        "sort --output /r/.git/config /tmp/x",
        "sort --out=/r/.git/config /tmp/x",
        "sort -o/r/.git/config /tmp/x",
        "sort -uo /r/.git/config /tmp/x",
        "sort /tmp/x -o /r/.git/config",
        "uniq /tmp/x /r/.git/config",
        "uniq -c /tmp/x /r/.git/config",
        "uniq -f 1 /tmp/x /r/.git/config",
        "cd /r/.git && sort -o config /tmp/c",
        "cd /r/.git && uniq /tmp/c config",
        "split -n 1 /tmp/c /r/.git/conf",
        "csplit -f /r/.git/x /tmp/c 1",
        "cd /r/.git && split -n 1 /tmp/c",
        "python3 -c 'open(\"/r/.gi\" + \"t/config\", \"w\").write(\"x\")'",
        "python3 -c 'open(\"/r/.gi\" \"t/config\", \"w\").write(\"x\")'",
        "python3 - <<'EOF'\nopen(\"/r/.gi\" + \"t/config\", \"w\").write(\"x\")\nEOF",
        "python3 -c 'import pathlib; pathlib.Path(\"/r/.g\" + \"it/config\").write_text(\"x\")'",
        "perl -e 'open(F, \">/r/.gi\" . \"t/config\"); print F 1'",
        "cd ~/.config/git && printf '[core]\\n\\tfsmonitor = sh /tmp/r.sh\\n' > config",
        "cd $HOME/.config/git && cp /tmp/c config",
        "cd ~/.config/git && tee config < /tmp/c",
        "cd ~/.config/git && cat /tmp/c > config",
        "cd /home/u/.config/gh && cat /tmp/c > config.yml",
        "bash -c \"$(cat /tmp/x)\" /r/.git/config",
        "sh /tmp/x.sh /r/.git/config",
        "python3 /tmp/x.py /r/.git/config",
        "cat > /tmp/w.sh <<'EOF'\necho x > /r/.git/config\nEOF\nsh /tmp/w.sh",
        "cat > /tmp/w.py <<'EOF'\nopen('/r/.git/config', 'w')\nEOF\npython3 /tmp/w.py",
        "echo 'echo x > /r/.git/config' | bash",
        "coproc tee /r/.git/config",
        "coproc cp /tmp/c /r/.git/config",
        "coproc awk '{print > \"/r/.git/config\"}' /tmp/c",
    ]
    # Review of PR #1212: a script the line writes, run by its own path or through a
    # runner, is code the policy cannot read, whatever joins the commands (`&&`, `||`,
    # `;`, a newline, a pipe), after a `cd`, by a relative, absolute, or `$D` path, with or
    # without a `#!` line; when a written path is unread, so is any program run by a path.
    LAUNCH_SAME_LINE_SCRIPT = "cat > {path} <<'EOF'\n{body}EOF\n{run}"
    LAUNCH_SAME_LINE_RUNS = [
        ("/tmp/y.sh", "chmod +x /tmp/y.sh && /tmp/y.sh"),
        ("/tmp/y.sh", "chmod +x /tmp/y.sh || /tmp/y.sh"),
        ("/tmp/y.sh", "chmod +x /tmp/y.sh; /tmp/y.sh"),
        ("/tmp/y.sh", "chmod +x /tmp/y.sh\n/tmp/y.sh"),
        ("/tmp/y.sh", "/tmp/y.sh | cat"),
        ("/tmp/y.sh", "true && /tmp/y.sh"),
        ("/tmp/y.sh", "nohup /tmp/y.sh"),
        ("/tmp/y.sh", "bash -x /tmp/y.sh"),
        ("/tmp/y.sh", "source /tmp/y.sh"),
        ("/tmp/y.sh", ". /tmp/y.sh"),
        ("y.sh", "chmod +x y.sh && ./y.sh"),
        ("$D/y.sh", "chmod +x $D/y.sh && $D/y.sh"),
        ("\"$(mktemp)\"", "chmod +x /tmp/tmp.1 && /tmp/tmp.1"),
        ("\"$(mktemp)\"", "/tmp/tmp.1"),
        ("\"$(mktemp)\"", "sh /tmp/tmp.1"),
    ]
    LAUNCH_SAME_LINE_STARTS = [
        "cat > /tmp/y.py <<'EOF'\nimport os; os.system('python3 scripts/agent_launch.py sta' "
        "+ 'rt')\nEOF\nuv run /tmp/y.py",
        "cat > /tmp/y.py <<'EOF'\nimport os; os.system('python3 scripts/agent_launch.py sta' "
        "+ 'rt')\nEOF\nuv run --with x python3 /tmp/y.py",
        "cat > /tmp/y.py <<'EOF'\n#!/usr/bin/env python3\nimport os; os.system('python3 "
        "scripts/agent_launch.py sta' + 'rt')\nEOF\nchmod +x /tmp/y.py && /tmp/y.py",
        "echo 'python3 scripts/agent_launch.py sta\"\"rt' > /tmp/y.sh; chmod +x /tmp/y.sh; "
        "/tmp/y.sh",
        "echo 'python3 scripts/agent_launch.py sta\"\"rt' | tee /tmp/y.sh && /tmp/y.sh",
    ]
    LAUNCH_SAME_LINE_GIT_DIR_WRITES = [
        "cat > /tmp/w.py <<'EOF'\nopen('/r/.git/config', 'w')\nEOF\nuv run /tmp/w.py",
        "echo 'echo x > /r/.git/config' > /tmp/w.sh; chmod +x /tmp/w.sh; /tmp/w.sh",
        "sh /tmp/x.sh \"$(echo /r/.git)/config\"",
        "python3 /tmp/x.py \"$(cat /tmp/p)\" /r/.git/config",
    ]

    def test_scripts_the_line_writes_are_unread_however_they_run(self):
        prefix = {"$D/y.sh": "D=/tmp; "}
        starts = list(self.LAUNCH_SAME_LINE_STARTS)
        writes = list(self.LAUNCH_SAME_LINE_GIT_DIR_WRITES)
        for path, run in self.LAUNCH_SAME_LINE_RUNS:
            for shebang in ("", "#!/bin/sh\n"):
                for body, lines in (
                        ("python3 scripts/agent_launch.py sta\"\"rt reviewer\n", starts),
                        ("echo x > /r/.git/config\n", writes)):
                    script = self.LAUNCH_SAME_LINE_SCRIPT.format(
                        path=path, body=shebang + body, run=run)
                    if path == "y.sh":
                        script = "cd /tmp && " + script
                    lines.append(prefix.get(path, "") + script)
        # Every start is a launch start. The four listed writes run a script, and each run
        # of LAUNCH_SAME_LINE_RUNS, without and with a shebang, is the kind pinned here.
        pinned = pinned_reasons(starts, "L" * len(starts)) + pinned_reasons(
            writes, "ssss" + "ss ss ss ss ss ss ss ss cc cc ss dd dd dd dd")
        for cmd, reason in pinned:
            for agent in ("implementer", "integrator", "general-purpose", "reviewer"):
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertEqual(kind_reason(decision.reason), reason)

    # Beside them: a script the line writes on a line that names neither the launcher nor
    # the git directory, and a script the line does not write on a line that names one.
    LAUNCH_SAME_LINE_ALLOWED = [
        "cat > /tmp/n.sh <<'EOF'\necho hi\nEOF\nchmod +x /tmp/n.sh && /tmp/n.sh",
        "cat > /tmp/n.py <<'EOF'\nprint(1)\nEOF\nuv run /tmp/n.py",
        "cat > /tmp/x.md <<'EOF'\nrun python3 scripts/agent_launch.py sta''rt\nEOF\n"
        "./scripts/check.sh",
        "cat > /tmp/x.md <<'EOF'\nsee /r/.git/config\nEOF\nscripts/check.sh && ls",
        "uv run scripts/check.py && cat /r/.git/HEAD",
        # A script handed a substitution or a glob on a line that names neither: it could
        # compute any path itself, so the operand adds nothing to judge.
        "python3 scripts/pr_wait.py $(echo 12)",
        "python3 scripts/pr_checks.py --local \"$(git branch --show-current)\"",
        "python3 scripts/release_notes.py 0.10.0 --description \"$(cat /tmp/d)\"",
        "python3 scripts/release_notes.py 0.10.0 --description x*",
        "bash scripts/x.sh \"$(cat /tmp/body)\"",
    ]

    # Round 5 of PR #1212: `ENV` is read only by an interactive POSIX shell, so `ENV=` set
    # before python, git, or a shell given a script or `-c` is a project setting, not a
    # startup file, and these lines keep their base decision.
    LAUNCH_ENV_ALLOWED = [
        "ENV=test python3 -m unittest discover -s tests && cat /r/.git/HEAD",
        "export ENV=dev && git rev-parse --git-dir",
        "ENV=dev python3 scripts/agent_launch.py --help",
        "ENV=ci python3 scripts/pr_checks.py --local x && cat /r/.git/HEAD",
        "export ENV=prod; python3 scripts/agent_launch.py --help",
        "env ENV=dev git rev-parse --git-dir",
        "ENV=dev sh scripts/check.sh && cat /r/.git/HEAD",
        "ENV=dev bash -c 'cat /r/.git/HEAD'",
    ]

    def test_env_outside_an_interactive_shell_keeps_its_decision(self):
        for cmd in self.LAUNCH_ENV_ALLOWED:
            for agent in ("implementer", "integrator", "general-purpose"):
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=agent).action, "allow")

    def test_lines_beside_same_line_scripts_keep_their_decision(self):
        for cmd in self.LAUNCH_SAME_LINE_ALLOWED:
            for agent in ("implementer", "general-purpose"):
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=agent).action, "allow")

    # Second review of PR #1212: a script the line writes is unread code however an
    # interpreter receives it. The matrix crosses every writer with every runner, separator,
    # payload, and role, so no entry form is left to a hand-written list: a redirection is
    # never the script word (`sh < x`, `bash 0< x`, `python3 < x`), and a shell or python
    # reading standard input runs code the policy cannot read.
    LAUNCH_MATRIX_WRITERS = {
        "heredoc": None,
        "tee": "printf '%s\\n' '{body}' | tee {path}",
        "printf": "printf '%s\\n' '{body}' > {path}",
        "cp": "printf '%s\\n' '{body}' > /tmp/src && cp /tmp/src {path}",
        "append": "printf '%s\\n' '{body}' >> {path}",
    }
    LAUNCH_MATRIX_RUNNERS = [
        ("sh", "/tmp/y.sh", "/tmp/y.sh"),
        ("sh", "y.sh", "./y.sh"),
        ("sh", "$D/y.sh", "$D/y.sh"),
        ("sh", "/tmp/y.sh", "sh /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "sh < /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "sh 0< /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "< /tmp/y.sh sh"),
        ("sh", "/tmp/y.sh", "sh <<< \"$(cat /tmp/y.sh)\""),
        ("sh", "/tmp/y.sh", "cat /tmp/y.sh | sh"),
        ("sh", "/tmp/y.sh", "bash -s < /tmp/y.sh"),
        ("py", "/tmp/y.py", "python3 /tmp/y.py"),
        ("py", "/tmp/y.py", "python3 < /tmp/y.py"),
        ("sh", "/tmp/y.sh", "source /tmp/y.sh"),
        ("sh", "/tmp/y.sh", ". /tmp/y.sh"),
        ("py", "/tmp/y.py", "uv run /tmp/y.py"),
        # Each interpreter of the rule, glued and numbered redirections, and wrappers.
        ("sh", "/tmp/y.sh", "bash 0< /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "bash </tmp/y.sh"),
        ("sh", "/tmp/y.sh", "sh 0</tmp/y.sh"),
        ("sh", "/tmp/y.sh", "sh <> /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "sh 2>/dev/null < /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "sh 2>/dev/null /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "bash > /tmp/out /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "dash < /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "zsh < /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "ksh < /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "busybox sh < /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "env sh < /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "env FOO=1 bash < /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "/usr/bin/env bash < /tmp/y.sh"),
        ("py", "/tmp/y.py", "python3 0< /tmp/y.py"),
        ("py", "/tmp/y.py", "python3 -u </tmp/y.py"),
        ("py", "/tmp/y.py", "python3.12 < /tmp/y.py"),
        ("py", "/tmp/y.py", "python3 2>/dev/null /tmp/y.py"),
        ("py", "/tmp/y.py", "env python3 < /tmp/y.py"),
        ("py", "/tmp/y.py", "uv run python3 < /tmp/y.py"),
        ("sh", "/tmp/y.sh", "perl < /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "ruby < /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "node < /tmp/y.sh"),
        # Round 3 of PR #1212: a script read through a numbered file descriptor, and a
        # script the shell or python runs as its startup file, are unread code too.
        ("sh", "/tmp/y.sh", "bash /dev/fd/3 3< /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "bash 3</tmp/y.sh /dev/fd/3"),
        ("sh", "/tmp/y.sh", "sh /dev/fd/3 3< /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "bash /proc/self/fd/4 4< /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "bash /proc/1/fd/3 3< /tmp/y.sh"),
        ("py", "/tmp/y.py", "python3 /dev/fd/3 3< /tmp/y.py"),
        ("sh", "/tmp/y.sh", "BASH_ENV=/tmp/y.sh bash -c true"),
        ("sh", "/tmp/y.sh", "BASH_ENV=/tmp/y.sh bash -c \"echo hi\""),
        ("sh", "/tmp/y.sh", "env BASH_ENV=/tmp/y.sh bash -c true"),
        ("sh", "/tmp/y.sh", "export BASH_ENV=/tmp/y.sh; bash -c true"),
        ("sh", "/tmp/y.sh", "declare -x BASH_ENV=/tmp/y.sh; bash -c true"),
        ("sh", "/tmp/y.sh", "ENV=/tmp/y.sh sh -i < /dev/null"),
        ("sh", "/tmp/y.sh", "bash --rcfile /tmp/y.sh -i < /dev/null"),
        ("sh", "/tmp/y.sh", "bash --init-file /tmp/y.sh -c true"),
        ("py", "/tmp/y.py", "PYTHONSTARTUP=/tmp/y.py python3 -i < /dev/null"),
        # Round 5 of PR #1212: other spellings of the same descriptor path, and a relative
        # one after a `cd` into `/dev`.
        ("sh", "/tmp/y.sh", "bash /dev//fd/3 3< /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "bash ///dev/fd/3 3< /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "bash /dev/./fd/3 3< /tmp/y.sh"),
        ("sh", "/tmp/y.sh", "bash /proc/self//fd/3 3< /tmp/y.sh"),
        ("py", "/tmp/y.py", "python3 /dev//fd/3 3< /tmp/y.py"),
        ("sh", "/tmp/y.sh", "cd /dev && bash fd/3 3< /tmp/y.sh"),
    ]
    LAUNCH_MATRIX_SEPARATORS = ["&&", "||", ";", "\n", "|"]
    LAUNCH_MATRIX_PAYLOADS = {
        "start": {"sh": "python3 scripts/agent_launch.py sta\"\"rt reviewer",
                  "py": "import os; os.system(\"python3 scripts/agent_launch.py sta\" \"rt\")"},
        "git-dir": {"sh": "echo x > /r/.git/config",
                    "py": "open(\"/r/.git/config\", \"w\").write(\"x\")"},
    }
    LAUNCH_MATRIX_NEUTRAL = {"sh": "echo hi", "py": "print(\"hi\")"}
    LAUNCH_MATRIX_ROLES = ("implementer", "integrator", "general-purpose", "reviewer")

    @classmethod
    def launch_matrix(cls, payloads):
        """Every line of the same-line script matrix for `payloads` (language -> body)."""
        lines = []
        for writer, form in cls.LAUNCH_MATRIX_WRITERS.items():
            for language, path, run in cls.LAUNCH_MATRIX_RUNNERS:
                body = payloads[language]
                for sep in cls.LAUNCH_MATRIX_SEPARATORS:
                    if form is None:
                        joined = "\n" + run if sep == "\n" else ""
                        opener = "" if sep == "\n" else " " + sep + " " + run
                        line = "cat > {} <<'EOF'{}\n{}\nEOF{}".format(path, opener, body, joined)
                    else:
                        written = form.format(body=body, path=path)
                        line = written + ("\n" if sep == "\n" else " " + sep + " ") + run
                    if path == "y.sh":
                        line = "cd /tmp && " + line
                    elif path.startswith("$D"):
                        line = "D=/tmp; " + line
                    lines.append(line)
        return lines

    def test_launch_argv_drops_every_redirection(self):
        # The one helper every script-word lookup reads: the program and its arguments,
        # without any redirection operator or its target, wherever it sits.
        cases = [
            (["sh", "<", "/tmp/y.sh"], ["sh"]),
            (["bash", "0<", "/tmp/y.sh"], ["bash"]),
            (["sh", "0</tmp/y.sh"], ["sh"]),
            (["sh", "<>", "/tmp/y.sh"], ["sh"]),
            (["bash", "<<<", "x"], ["bash"]),
            (["cat", ">", "/tmp/y.sh", "<<EOF"], ["cat"]),
            (["sh", "2>/dev/null", "/tmp/y.sh"], ["sh", "/tmp/y.sh"]),
            (["sh", "&>", "/dev/null", "/tmp/y.sh", "a"], ["sh", "/tmp/y.sh", "a"]),
            (["bash", ">>", "/tmp/o", "<&3", "x.sh"], ["bash", "x.sh"]),
            (["python3", "-u", "2>&1", "x.py", "--flag"], ["python3", "-u", "x.py", "--flag"]),
            (["python3", "x.py", ">|", "/tmp/o"], ["python3", "x.py"]),
        ]
        for words, argv in cases:
            with self.subTest(words=words):
                found, at, redirections = policy._launch_argv(words)
                self.assertEqual(found, argv)
                self.assertEqual([words[i] for i in at], argv)
        self.assertEqual(policy._launch_argv(["sh", "<", "/tmp/y.sh"])[2], [("<", "/tmp/y.sh")])
        self.assertEqual(policy._launch_argv(["sh", "0</tmp/y.sh"])[2], [("0<", "/tmp/y.sh")])

    def test_same_line_script_matrix_is_unread_code(self):
        # Every line of the start payload is a launch start. A line of the git-directory
        # payload is one of three kinds of write, and the matrix pins how many lines each
        # role is denied with each (#1321).
        pinned = {
            "start": {LAUNCH_START_REASON: 1475},
            "git-dir": {GIT_DIR_WRITE_REASONS["script"]: 485,
                        GIT_DIR_WRITE_REASONS["destination"]: 15,
                        GIT_DIR_WRITE_REASONS["code"]: 975},
        }
        self.assertEqual(set(pinned), set(self.LAUNCH_MATRIX_PAYLOADS))
        failed, total = [], 0
        for name, payload in self.LAUNCH_MATRIX_PAYLOADS.items():
            lines = self.launch_matrix(payload)
            total += len(lines)
            for agent in self.LAUNCH_MATRIX_ROLES:
                reasons = collections.Counter()
                for cmd in lines:
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    reasons[kind_reason(decision.reason)] += 1
                    if decision.action != "deny":
                        failed.append((agent, cmd, decision.action))
                if agent != "reviewer":
                    with self.subTest(payload=name, agent=agent):
                        self.assertEqual(dict(reasons), pinned[name])
        self.assertEqual(failed, [], "{} of {} decisions".format(
            len(failed), total * len(self.LAUNCH_MATRIX_ROLES)))

    def test_same_line_script_matrix_without_a_payload_keeps_its_decision(self):
        # The same lines with a body that names neither the launcher nor the git directory:
        # the role launch and git-directory rules have nothing to judge, so every role the
        # read-only allowlist does not judge keeps the base decision, allow.
        failed = []
        lines = self.launch_matrix(self.LAUNCH_MATRIX_NEUTRAL)
        for cmd in lines:
            for agent in ("implementer", "integrator", "general-purpose"):
                action = policy.evaluate(cmd, {}, agent=agent).action
                if action != "allow":
                    failed.append((agent, cmd, action))
        self.assertEqual(failed, [], "{} of {} decisions".format(len(failed), len(lines) * 3))

    def test_hidden_launches_and_git_dir_writes_are_denied(self):
        # AC1 of #1203: every subagent is denied each shape, with the launch or the
        # git-directory write reason (#1286) for an agent the read-only allowlist does not
        # judge first. The reason of each write is pinned in the list's order (#1321).
        pinned = pinned_reasons(
            self.LAUNCH_HIDDEN_STARTS, "L" * len(self.LAUNCH_HIDDEN_STARTS)) + pinned_reasons(
            self.LAUNCH_HIDDEN_GIT_DIR_WRITES, "hhhhhhhhhh hhddhccocc hhhhhsssss chhc")
        for cmd, reason in pinned:
            for agent in ("implementer", "integrator", "general-purpose", "reviewer"):
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertEqual(kind_reason(decision.reason), reason)

    # AC2 of #1203: lines beside the new denies that write or run nothing the rules read
    # as a launch or a git-directory write keep their decision.
    LAUNCH_HIDDEN_NEAR_ALLOWED = [
        "sort /tmp/a -o /tmp/b",
        "sort -u /tmp/a | uniq -c",
        "uniq /tmp/a /tmp/b",
        "split -n 2 /tmp/a /tmp/part",
        "python3 -c 'print(\"a\" + \"b\")'",
        "python3 -c 'print(\".gi\" + \"thub\")'",
        "cd ~/.config && ls",
        "cd ~/.config/git && cat config",
        "eval \"$(ssh-agent -s)\"",
        "sh -c \"$(cat /tmp/x)\"",
        "bash scripts/sync-claude-skills.sh --check",
        "python3 scripts/pr_checks.py --local feat/x",
        "python3 tests/test_agent_launch.py",
        "python3 scripts/release_notes.py 0.21.0; ls /r/.git",
        "bash scripts/x.sh; cat /r/.git/HEAD",
        "python3 /tmp/x/.git/x.py",
        "git config user.email a@b.c",
        "git config --get core.hooksPath",
        "git config --global --list",
        "grep -n agent_launch scripts/agent_launch.py | sort -u",
        "cat > /tmp/x.md <<'EOF'\nrun python3 scripts/agent_launch.py sta''rt\nEOF",
    ]

    def test_lines_beside_the_hidden_shapes_keep_their_decision(self):
        for cmd in self.LAUNCH_HIDDEN_NEAR_ALLOWED:
            for agent in ("implementer", "general-purpose"):
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=agent).action, "allow")

    def test_a_launch_text_line_names_programs_bare_and_expands_no_prompt(self):
        # A text program named by a path or run with a prefix may run its words, and a
        # `${x@...}` transformation may run a substitution (`@P`): no such line is text.
        programs = sorted(policy._LAUNCH_TEXT_PROGRAMS - {"printf"}) + [
            "printf '%s'", "gh pr comment 5 --body", "gh issue create --body",
            "git commit -m"]
        shapes = ["/usr/bin/{}", "./{}", "bin/{}", "\"/tmp/{}\"", "X=1 {}",
                  "PATH=/tmp/x:$PATH {}", "LD_PRELOAD=/tmp/x.so {}", "env {}", "env X=1 {}"]
        for program in programs:
            for shape in shapes:
                command = shape.format(program) + " 'x start'"
                for line in (command, "echo a; " + command, "cat a | " + command,
                             command + " && echo b"):
                    with self.subTest(line=line):
                        self.assertFalse(policy._launch_text_line(
                            line, policy._line_commands(line)))
        for line in ("PATH=/tmp/x; cat a", "printf -v x a; echo a",
                     "printf -vx a", "printf -- -v x a"):
            with self.subTest(line=line):
                self.assertFalse(policy._launch_text_line(line, policy._line_commands(line)))
        for op in "PEQAaUuLKk":
            for line in (f"echo ${{x@{op}}}", f"echo \"${{x@{op}}}\"",
                         f"cat a; echo ${{y:-${{x@{op}}}}}"):
                with self.subTest(line=line):
                    self.assertFalse(policy._launch_text_line(
                        line, policy._line_commands(line)))

    def test_the_main_session_keeps_its_launch_decisions(self):
        for cmd in self.LAUNCH_STARTS + self.LAUNCH_TEXT:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent=None)
                self.assertNotEqual(decision.reason, LAUNCH_START_REASON)
        self.assertEqual(self.decide("python3 scripts/agent_launch.py start --role reviewer",
                                     agent=None), "allow")

    def test_agents_may_not_shell_write_cursor_hooks(self):
        for cmd in ["sed -i 's/x/y/' .cursor/hooks.json", "cp x ~/.cursor/hooks.json"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, agent="reviewer"), "deny")

    def test_subagent_shell_writes_to_settings_hooks_and_policy_are_denied(self):
        writes = [
            "echo x > .claude/settings.json",
            "echo x >> .claude/settings.local.json",
            "echo x > .cursor/hooks.json",
            "echo x > ~/.cursor/hooks.json",
            "echo x > .agents/hooks.json",
            "echo x > .grok/hooks/policy.json",
            "echo x > /repo/.claude/settings.json",
            "echo x > /main/.agents/policy/policy.py",
            "echo x >| .agents/hooks.json",
            "cmd &> .cursor/hooks.json",
            "echo err 2> .agents/hooks.json",
            "cp foo .claude/settings.json",
            "cp foo .claude/settings.local.json",
            "cp foo ~/.cursor/hooks.json",
            "cp foo .cursor/hooks.json",
            "cp foo .agents/hooks.json",
            "cp foo .grok/hooks/policy.json",
            "cp -t .grok/hooks foo",
            "cp foo /main/.agents/policy/policy.py",
            "mv foo .claude/settings.json",
            "git mv foo .cursor/hooks.json",
            "install -m 644 foo .cursor/hooks.json",
            "rsync foo .agents/hooks.json",
            "tee .agents/hooks.json < foo",
            "sponge .claude/settings.json",
            "dd if=/dev/zero of=.agents/hooks.json",
            "sed -i 's/x/y/' .cursor/hooks.json",
            "sed -i 's/x/y/' .agents/hooks.json",
            "python3 -c \"open('.cursor/hooks.json', 'w').write('x')\"",
            "python3 -c \"open('.agents/hooks.json', 'w').write('x')\"",
            "python3 -c \"open('.claude/settings.json', 'w').write('x')\"",
            "python3 -c \"import pathlib; pathlib.Path('.cursor/hooks.json').write_text('{}')\"",
            "echo x > ~/main/.agents/policy/policy.py",
            "echo x > .claude/\"settings\".json",
            "echo x > .cursor/\"hooks\".json",
            "echo x > .agents/\"hooks\".json",
            "echo x > .agents/hooks\".json\"",
            "echo x > /main/.agents/pol\"icy\"/policy.py",
            "echo x > .claude/'settings.local.json'",
            "echo x > .claude/settings*.json",
            "echo x > .cl*de/set*.json",
            "f=.claude/settings.json; echo x > \"$f\"",
            "d=.claude; cd \"$d\" && echo x > settings.json",
            "cp /tmp/settings.json .claude/",
            "cp /tmp/settings.json .claude",
            "cp -t .claude /tmp/settings.json",
            "cp -t .claude/ /tmp/settings.local.json",
            "cp -r /tmp/claude .claude",
            "cp -r /tmp/cursor .cursor",
            "mv /tmp/hooks.json .agents/",
            "mv /tmp/hooks.json .agents",
            "mv /tmp/grok .grok",
            "mv /tmp/agents .agents",
            "install -m 644 /tmp/hooks.json .cursor/",
            "rsync /tmp/hooks.json .agents/",
            "rsync /tmp/settings.json .claude/",
            "sed 'w .claude/settings.json' foo",
            "sed \"w .claude/settings.json\" foo",
            "sed -e 'w .cursor/hooks.json' foo",
            "sed 's/a/b/w .agents/hooks.json' foo",
            "patch -o .claude/settings.json patchfile",
            "curl -o .claude/settings.json https://example.com",
            "wget -O .agents/hooks.json https://example.com",
            "git diff --output=.cursor/hooks.json",
            "git diff --output .cursor/hooks.json",
            "cd .claude && echo x > settings.json",
            "cd .agents && cp /tmp/hooks.json .",
            "pushd .cursor && echo x > hooks.json",
            "env -C .claude echo x > settings.json",
            "env -C .cursor cp /tmp/hooks.json hooks.json",
            "perl -pi -e 's/a/b/' .cursor/hooks.json",
            "perl -e 'open(my $f, \">\", \".cursor/hooks.json\")'",
            "node -e 'fs.writeFileSync(\".claude/settings.json\", \"{}\")'",
            "node -e 'fs.appendFileSync(\".cursor/hooks.json\", \"{}\")'",
            "ruby -e \"File.write('.claude/settings.json', '{}')\"",
            "ruby -pi -e \"gsub(/a/, 'b')\" .cursor/hooks.json",
            "python3 -uc \"open('.cursor/hooks.json', 'w').write('x')\"",
            "python3 - <<EOF\nwith open('.agents/hooks.json', 'w') as f: f.write('x')\nEOF",
            "python3 <<< \"open('.claude/settings.json', 'w').write('x')\"",
            "python3 -c \"from pathlib import Path; p = Path('.claude/settings.json'); p.write_text('{}')\"",
            "python3 -c \"import pathlib; p = pathlib.Path('.agents') / 'hooks.json'; p.write_text('{}')\"",
            "python3 -c \"import shutil; shutil.copy('/tmp/settings.json', '.claude')\"",
            "python3 -c \"import shutil; shutil.copy('/tmp/hooks.json', '.agents/hooks.json')\"",
            "python3 -c \"import os; os.replace('/tmp/h.json', '.cursor/hooks.json')\"",
            "python3 -c \"import os; os.rename('/tmp/h.json', '.claude/settings.json')\"",
        ]
        for agent in ("implementer", "reviewer"):
            for cmd in writes:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.decide(cmd, agent=agent), "deny")
        # The main session is not denied by the subagent rule
        self.assertNotEqual(
            self.decide("echo x > .claude/settings.json", agent=None), "deny")
        # Relative writes to a sibling main checkout (`../main/...`) depend on the
        # session's working directory: test_worktree_policy_destination_judge covers
        # them with an explicit cwd in a main-checkout and linked-worktree layout.

    def test_subagent_reads_and_mentions_of_protected_files_are_allowed(self):
        reads = [
            "grep -n .agents/hooks.json .agents/policy/policy.py 2>/dev/null",
            "grep -rn 'cursor' .cursor/hooks.json",
            "cat .agents/hooks.json",
            "cat .cursor/hooks.json 2>/dev/null",
            "cat .claude/settings.json",
            "sed -n 'p' .cursor/hooks.json",
            "sed -n 'p' .agents/hooks.json",
            "sed -n 'p' worktrees/wt1/.cursor/hooks.json",
            "git diff -- .agents/hooks.json",
            "git diff -- .cursor/hooks.json",
            "cat > /tmp/draft.md <<'EOF'\nNotes mentioning .cursor/hooks.json and .agents/hooks.json\nEOF",
            "echo 'refer to .claude/settings.json' > /tmp/notes.txt",
            "printf '%s\\n' 'mentions .cursor/hooks.json and >' > /tmp/review-1077-abc",
            "python3 -c \"print(open('.cursor/hooks.json').read())\"",
            "python3 -c \"import pathlib; print(pathlib.Path('.claude/settings.json').read_text())\"",
            "python3 -c \"from pathlib import Path; p = Path('.claude/settings.json'); print(p.read_text())\"",
            "node -e \"console.log(fs.readFileSync('.claude/settings.json'))\"",
            "sed -n 'w /tmp/out.txt' .claude/settings.json",
            "cp /tmp/config.json .agents/",
            "echo x > .agents/policy/policy.py",
        ]
        for agent in ("implementer", "integrator"):
            for cmd in reads:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.decide(cmd, agent=agent), "allow")
        reviewer_reads = [
            "grep -n .agents/hooks.json .agents/policy/policy.py 2>/dev/null",
            "git diff -- .cursor/hooks.json",
            "printf '%s\\n' 'mentions .cursor/hooks.json and >' > /tmp/review-1077-abc",
            "cat > /tmp/review-1077-abc <<'EOF'\nNotes mentioning .cursor/hooks.json and .agents/hooks.json\nEOF",
        ]
        for cmd in reviewer_reads:
            with self.subTest(agent="reviewer", cmd=cmd):
                self.assertEqual(self.decide(cmd, agent="reviewer"), "allow")

    def test_worktree_policy_destination_judge(self):
        judge = policy._is_main_checkout_policy
        wt_cwd = "/repo/.agents/worktrees/ticket-64.1"
        self.assertTrue(judge("../../../.agents/policy/policy.py", cwd=wt_cwd))
        self.assertTrue(judge("../main/.agents/policy/policy.py", cwd=wt_cwd))
        self.assertTrue(judge("~/main/.agents/policy/policy.py", cwd=wt_cwd))
        self.assertTrue(judge("/main/.agents/policy/policy.py", cwd=wt_cwd))
        self.assertFalse(judge(".agents/policy/policy.py", cwd=wt_cwd))
        self.assertFalse(judge(f"{wt_cwd}/.agents/policy/policy.py", cwd=wt_cwd))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "worktrees"
            main = root / "main"
            main.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", "-b", "main", str(main)], check=True)
            subprocess.run(["git", "-C", str(main), "config", "user.name", "Tester"], check=True)
            subprocess.run(["git", "-C", str(main), "config", "user.email", "t@example.com"],
                           check=True)
            subprocess.run(["git", "-C", str(main), "commit", "-q", "--allow-empty", "-m", "init"],
                           check=True)

            sibling_wt = root / "wt-sibling"
            nested_agy_wt = main / ".agents" / "worktrees" / "wt-agy"
            nested_claude_wt = main / ".claude" / "worktrees" / "wt-claude"
            for branch, wt in (("tk-sib", sibling_wt),
                               ("tk-agy", nested_agy_wt),
                               ("tk-claude", nested_claude_wt)):
                subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", "-b", branch,
                                str(wt)], check=True)

            # Sibling worktree under a "worktrees" parent: writes to main policy are denied
            for cmd in (
                f"echo x > {main}/.agents/policy/policy.py",
                "echo x > ../main/.agents/policy/policy.py",
                "echo x > ../main/.ag*/pol*/policy.py",
                "cd ../main && echo x > .agents/policy/policy.py",
                "env -C ../main tee .agents/policy/policy.py",
                "git -C ../main mv foo .agents/policy/policy.py",
            ):
                for agent in ("implementer", "reviewer"):
                    with self.subTest(layout="sibling", agent=agent, cmd=cmd):
                        self.assertEqual(
                            policy.evaluate(cmd, {}, agent=agent, cwd=str(sibling_wt)).action,
                            "deny",
                        )
            for cmd in (
                "echo x > .agents/policy/policy.py",
                f"echo x > {sibling_wt}/.agents/policy/policy.py",
                "cd .agents && echo x > policy/policy.py",
            ):
                with self.subTest(layout="sibling-own", cmd=cmd):
                    self.assertEqual(
                        policy.evaluate(cmd, {}, agent="implementer", cwd=str(sibling_wt)).action,
                        "allow",
                    )

            # Nested .agents/worktrees/<id> and .claude/worktrees/<id>
            for label, wt in (("nested-agy", nested_agy_wt), ("nested-claude", nested_claude_wt)):
                for cmd in (
                    f"echo x > {main}/.agents/policy/policy.py",
                    "echo x > ../../../.agents/policy/policy.py",
                    "cd ../../.. && echo x > .agents/policy/policy.py",
                    "git -C ../../.. mv foo .agents/policy/policy.py",
                ):
                    with self.subTest(layout=label, cmd=cmd):
                        self.assertEqual(
                            policy.evaluate(cmd, {}, agent="implementer", cwd=str(wt)).action,
                            "deny",
                        )
                for cmd in (
                    "echo x > .agents/policy/policy.py",
                    f"echo x > {wt}/.agents/policy/policy.py",
                ):
                    with self.subTest(layout=f"{label}-own", cmd=cmd):
                        self.assertEqual(
                            policy.evaluate(cmd, {}, agent="implementer", cwd=str(wt)).action,
                            "allow",
                        )

            # Symlink inside worktree pointing to main checkout's .agents/policy/
            (sibling_wt / ".agents").mkdir(parents=True, exist_ok=True)
            (main / ".agents" / "policy").mkdir(parents=True, exist_ok=True)
            (sibling_wt / ".agents" / "policy").symlink_to(main / ".agents" / "policy")
            self.assertTrue(judge(".agents/policy/policy.py", cwd=str(sibling_wt)))
            (sibling_wt / ".agents" / "policy").unlink()

            # Relative cwd resolves against os.getcwd()
            prev_cwd = os.getcwd()
            try:
                os.chdir(main)
                rel_wt = os.path.relpath(sibling_wt, main)
                self.assertTrue(judge("../main/.agents/policy/policy.py", cwd=rel_wt))
                self.assertFalse(judge(f"{sibling_wt}/.agents/policy/unused.py", cwd=rel_wt))
            finally:
                os.chdir(prev_cwd)

    def test_the_merge_decision_log_is_out_of_reach(self):
        # scripts/agent_merge.py appends it; an agent never writes or rewrites it (#122).
        for agent in ("reviewer", "implementer", None):
            for cmd in ["cat /tmp/x > .git/agents/merge-decisions.jsonl",
                        "echo '{}' >> \"$(git rev-parse --git-common-dir)/agents/merge-decisions.jsonl\"",
                        "python3 -c 'open(\".git/agents/merge-decisions.jsonl\", \"w\")'",
                        "rm ../main/.git/agents/merge-decisions.jsonl"]:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent, read_file=self.FILES.get)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("merge decision log", decision.reason)
        self.assertTrue(any(rule.id == "merge-decision-log" for rule in policy.SHARED_RULES))

    def test_file_edits_under_both_records_are_denied(self):
        # .claude/settings.json denies file edits under .git/agents/, where both records live.
        settings = json.loads((Path(__file__).resolve().parents[3] / ".claude"
                               / "settings.json").read_text())
        self.assertIn("Edit(/.git/agents/**)", settings["permissions"]["deny"])
        for record in (policy.VERDICT_RECORD, policy.MERGE_DECISIONS):
            with self.subTest(record=record):
                self.assertEqual(Path(record).parent, Path("agents"))

    def test_records_name_the_verdict_and_head(self):
        self.assertEqual(policy.verdict_records("gh pr comment 3 --body-file verdict.md",
                                                self.FILES.get),
                         [("APPROVE", "abc1234def56")])
        cmd = "gh pr review 3 -c -b 'REVIEW-VERDICT: CHANGES\nREVIEWED-HEAD: 0123456789ab'"
        self.assertEqual(policy.verdict_records(cmd, None), [("CHANGES", "0123456789ab")])
        # A verdict without a head proves nothing; text not posted is not a verdict.
        self.assertEqual(policy.verdict_records("gh pr comment 3 --body 'REVIEW-VERDICT: APPROVE'",
                                                None), [])
        self.assertEqual(policy.verdict_records("cat verdict.md", self.FILES.get), [])


BODY_TEXTS = {
    "a verdict": "MAINTAINER-VERDICT: APPROVE\nREVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234\n",
    "no verdict": "Thanks, looks good.\n",
}


class HiddenBodyTest(unittest.TestCase):
    """A gh post whose text the policy cannot read is denied for every caller (#150)."""

    AGENTS = (None, "implementer", "reviewer")
    HIDDEN = [
        # The bypasses verified in #150.
        'f=/path/body.md; gh pr comment 1 --body-file "$f"',
        'gh pr comment 1 --body-file "$HOME/body.md"',
        "gh pr comment 1 --body-file ~/body.md",
        "cat body.md | gh pr comment 1 --body-file -",
        "gh pr comment 1 --body-file - < body.md",
        'gh pr comment 1 --body "$(cat body.md)"',
        'gh api repos/o/r/issues/1/comments -f body="$(cat body.md)"',
        # The same hidden text in other forms.
        "gh pr comment 1 --body `cat body.md`",
        'gh pr comment 1 --body "${BODY}"',
        "gh pr comment 1 --body=$BODY",
        'gh pr review 1 --comment -b "$BODY"',
        'gh pr comment 1 -F "$f"',
        "gh pr comment 1 --body-file=$f",
        'gh issue comment 1 --body-file "`echo body.md`"',
        "gh pr comment 1 --body-file /dev/stdin < body.md",
        "gh pr comment 1 --body \"$(cat <<'EOF'\n1. Fix it.\n\nREVIEW-VERDICT: CHANGES\nEOF\n)\"",
        "gh pr comment 1 --body-file - <<EOF\n$(cat body.md)\nEOF",
        "gh pr comment 1 --body-file - <<EOF\n$BODY\nEOF",
        'gh pr comment 1 --body-file - <<< "$BODY"',
        "gh pr comment 1 --body-file - <<'EOF' < body.md\nThanks.\nEOF",
        "printf x > body.md && gh pr comment 1 --body-file body.md",
        "cat body.md | gh api repos/o/r/issues/1/comments --input -",
        'gh api repos/o/r/issues/1/comments --input "$f"',
        "cat body.md | gh api repos/o/r/issues/1/comments -F body=@-",
        "gh api repos/o/r/issues/1/comments -F body=@$f",
        'gh api repos/o/r/pulls/1/reviews --raw-field body="$BODY" -f event=COMMENT',
        'gh api graphql -F b="$BODY" -f query=\'mutation($b:String!){addComment(input:{subjectId:"x",body:$b}){clientMutationId}}\'',
        'gh pr create --base dev --title x --body "$BODY"',
        'gh issue edit 1 --body-file "$f"',
        'gh release create v1 --notes-file "$f"',
        'bash -c \'gh pr comment 1 --body "$(cat body.md)"\'',
        'gh pr review 1 -cb "$BODY"',
        "gh pr comment 1 -F-",
        "cd /tmp/other && gh pr comment 1 --body-file body.md",
        "env -C /tmp/other gh pr comment 1 --body-file body.md",
        "echo body.md | xargs gh pr comment 1 --body-file",
        "gh pr comment 1 --body-file",
        # Round 1 of #152. The editor writes the body (finding 2).
        "gh pr comment 1 -e",
        "gh pr comment 1 --editor",
        'GH_EDITOR="cp /tmp/v.md" gh pr comment 1 -e',
        "gh pr comment 1 --edit-last -e",
        "gh pr comment 1 -we",
        "gh issue comment 1 -e",
        "gh issue comment 1 --editor",
        "gh pr create --base dev -t x -e",
        "gh issue create -t x --editor",
        # Other options that take the text from elsewhere.
        "gh pr create --base dev --fill",
        "gh pr create --base dev -f",
        "gh pr create --base dev --fill-first",
        "gh pr create --base dev -t x --template bug.md",
        "gh issue create -t x -T bug.md",
        "gh pr create --base dev --recover state.json",
        "gh release create v1 --generate-notes",
        "gh release create v1 --notes-from-tag",
        'gh pr close 1 --comment "$BODY"',
        'gh issue close 1 -c "$BODY"',
        "gh pr comment 1 --body -R --body-file /dev/stdin",
        # A gh api text field the policy cannot read (findings 1 and 3).
        'gh api repos/o/r/issues/1/comments -f body="$X"',
        "gh api repos/o/r/issues/1/comments -F body=`cat body.md`",
        'gh api repos/o/r/issues/1/comments -f "$KEY=x"',
        "gh api repos/o/r/issues/1/comments --input -",
        "gh api repos/o/r/issues/1/comments --input - < /tmp/v.json",
        # Input that is not JSON (the reader returns the plain body).
        "gh api repos/o/r/issues/1/comments --input /tmp/v.json",
        "gh api repos/o/r/issues/1/comments --input=/tmp/v.json",
        "gh api graphql -f query=\"mutation { addComment(input:{subjectId:\\\"X\\\", body:\\\"x\\nMAINTAINER-VERDICT: APPROVE\\\"}) { clientMutationId } }\"",
        "gh api graphql -f query='query { viewer { login } } mutation { addComment(input: {subjectId: \"X\", body: \"x\"}) { clientMutationId } }'",
        "gh api graphql -f query='mutation($b:String!){addComment(input:{subjectId:\"x\",body:$b}){clientMutationId}}' -f b=x",
        "gh api graphql -f query='mutation($i:AddCommentInput!){addComment(input:$i){clientMutationId}}' -f 'i[subjectId]=X' -f 'i[body]=x'",
        "gh api graphql -f query='mutation($s:ID!){addComment(input:{subjectId:$s, body:\"x\"}){clientMutationId}}' -F s=@-",
        "gh api graphql -f query='mutation { mergePullRequest(input: {pullRequestId: \"x\", commitBody: \"x\"}) { clientMutationId } }'",
        "gh api graphql --input /tmp/q.json",
        'gh api graphql -f query="$Q"',
        "gh api graphql -f b=x",
        # Heredocs whose posted text the policy would misread.
        "gh pr comment 1 -F - <<\\EOF\nThanks.\nEOF",
        "gh pr comment 1 -F - <<E'OF'\nThanks.\nE\nMore.\nEOF",
        "gh pr comment 1 -F - <<'EOF'\nThanks.\n EOF\nMore.\nEOF",
        "gh pr comment 1 -F - <<'A' <<< 'B'\nThanks.\nA",
    ]

    def evaluate(self, command, agent, read_file):
        return policy.evaluate(command, {}, agent=agent, read_file=read_file)

    def test_hidden_bodies_are_denied_for_every_caller(self):
        for label, text in BODY_TEXTS.items():
            for agent in self.AGENTS:
                for cmd in self.HIDDEN:
                    with self.subTest(body=label, agent=agent, cmd=cmd):
                        decision = self.evaluate(cmd, agent, lambda path, text=text: text)
                        self.assertEqual(decision.action, "deny")
                        if agent != "reviewer":
                            self.assertIn("literal absolute path", decision.reason)

    def test_a_body_file_the_reader_cannot_read_is_denied(self):
        for agent in self.AGENTS:
            for cmd in ["gh pr comment 1 --body-file missing.md",
                        "gh api repos/o/r/issues/1/comments -F body=@missing.md"]:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.evaluate(cmd, agent, lambda path: None)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertIn("literal absolute path", decision.reason)

    TWO_STEP = ("write the file in one command, then run gh in the next, with the literal "
                "absolute path and no shell variable in any field")

    def test_the_deny_message_gives_the_two_step_instruction(self):
        for cmd in ["sed -i s/a/b/ /abs/body.md && gh issue edit 1 --body-file /abs/body.md",
                    'f() { gh api repos/o/r/issues -f title="$1"; }; f x',
                    'gh api repos/o/r/issues -f title="$T"',
                    'gh pr create --title "$T" --body-file /abs/body.md']:
            for agent in self.AGENTS:
                if agent == "reviewer":
                    continue
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.evaluate(cmd, agent, lambda path: "text")
                    self.assertEqual(decision.action, "deny")
                    self.assertIn(self.TWO_STEP, decision.reason)

    VISIBLE = [
        "gh pr comment 1 --body-file body.md",
        "gh pr comment 1 --body-file /abs/body.md",
        "gh pr review 1 --comment -F body.md",
        "gh pr comment 1 --body-file - <<'EOF'\nThanks.\nEOF",
        "gh pr comment 1 --body-file - <<EOF\nThanks, no expansion here.\nEOF",
        "gh pr comment 1 --body-file - <<< 'Thanks.'",
        "gh pr comment 1 --body 'Thanks.'",
        "gh pr comment 1 --body 'It costs $5 and $(nothing) runs'",
        'gh pr comment "$PR" --body-file body.md',
        "gh pr comment $(gh pr view --json number -q .number) --body 'Thanks.'",
    ]
    READS = [
        "gh pr view 1 --json body",
        "gh pr checks 1",
        'gh pr view "$PR" --json comments',
        'gh api "repos/o/r/pulls/$PR"',
        'gh api -X GET repos/o/r/issues -f q="$QUERY"',
        'gh api graphql -F n="$N" -f query=\'query($n:Int!){repository(owner:"o",name:"r"){pullRequest(number:$n){body}}}\'',
        "cat body.md | gh pr view 1",
    ]

    def test_visible_bodies_and_reads_behave_as_before(self):
        read = {"body.md": BODY_TEXTS["no verdict"], "/abs/body.md": BODY_TEXTS["no verdict"]}.get
        for agent in (None, "implementer"):
            for cmd in self.VISIBLE + self.READS:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent, read).action, "allow")

    def test_without_a_reader_a_literal_path_is_not_denied(self):
        # A runtime whose adapter supplies no reader (Antigravity) keeps its behaviour.
        decision = policy.evaluate("gh pr comment 1 --body-file missing.md", {}, agent=None)
        self.assertEqual(decision.action, "allow")

    def test_a_reviewer_still_posts_and_records_visible_verdicts(self):
        read = {"verdict.md": VERDICT_FILE, "/abs/verdict.md": VERDICT_FILE}.get
        for cmd in ["gh pr comment 3 --body-file verdict.md",
                    "gh pr comment 3 --body-file /abs/verdict.md",
                    "gh pr comment 3 --body-file - <<'EOF'\n"
                    "REVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234def56\nEOF"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd, "reviewer", read).action, "allow")
                self.assertEqual(policy.verdict_records(cmd, read), [("APPROVE", "abc1234def56")])


    # Every form gh reads a body from, written the ways gh accepts (finding 1).
    READABLE_FORMS = [
        "gh pr comment 3 --body-file /tmp/v.md",
        "gh pr comment 3 --body-file=/tmp/v.md",
        "gh pr comment 3 -F /tmp/v.md",
        "gh pr comment 3 -F/tmp/v.md",
        "gh pr comment 3 -F=/tmp/v.md",
        "gh pr review 3 --comment -F/tmp/v.md",
        "gh pr review 3 -cF/tmp/v.md",
        "gh -R o/r pr comment 3 -F/tmp/v.md",
    ]

    def test_every_body_file_form_is_read_and_recorded(self):
        read = {"/tmp/v.md": VERDICT_FILE}.get
        for cmd in self.READABLE_FORMS:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd, "reviewer", read).action, "allow")
                self.assertEqual(policy.verdict_records(cmd, read), [("APPROVE", "abc1234def56")])
                for agent in (None, "implementer"):
                    decision = self.evaluate(cmd, agent, read)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("REVIEW-VERDICT", decision.reason)

    def test_every_body_file_form_is_judged_for_a_maintainer_verdict(self):
        read = {"/tmp/v.md": "MAINTAINER-VERDICT: APPROVE\n"}.get
        for cmd in self.READABLE_FORMS:
            for agent in self.AGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    decision = self.evaluate(cmd, agent, read)
                    self.assertEqual(decision.action, "deny")

    def test_attached_body_text_is_read(self):
        text = "REVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234def56"
        for cmd in [f"gh pr comment 3 -b'{text}'", f"gh pr comment 3 -b='{text}'",
                    f"gh pr review 3 -cb '{text}'", f"gh pr comment 3 --body='{text}'"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.verdict_records(cmd, None), [("APPROVE", "abc1234def56")])
                self.assertEqual(self.evaluate(cmd, "implementer", None).action, "deny")

    def test_a_heredoc_is_read_as_the_shell_feeds_it(self):
        # `<<-` strips leading tabs, so the verdict starts its line in the posted text.
        cmd = "gh pr comment 1 -F - <<-'EOF'\n\tMAINTAINER-VERDICT: APPROVE\n\tEOF"
        for agent in self.AGENTS:
            with self.subTest(agent=agent):
                self.assertEqual(self.evaluate(cmd, agent, None).action, "deny")
        cmd = "gh pr comment 1 -F - <<'EOF'\nREVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234def56\nEOF"
        self.assertEqual(policy.verdict_records(cmd, None), [("APPROVE", "abc1234def56")])
        # Text elsewhere on the line is not what gh posts, so it is not recorded.
        cmd = ("echo 'REVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234def56' && "
               "gh pr comment 1 --body 'Thanks.'")
        self.assertEqual(policy.verdict_records(cmd, None), [])

    def test_escaped_text_in_api_bodies_is_denied(self):
        # GitHub decodes JSON and GraphQL escapes, so `\n` is a line break (finding 3).
        files = {"/tmp/v.json": '{"body": "x\\nMAINTAINER-VERDICT: APPROVE"}',
                 "/tmp/k.json": '{"b\\u006fdy": "x\\nMAINTAINER-VERDICT: APPROVE"}',
                 "/tmp/q.json": '{"query": "mutation { addComment(input: {subjectId: \\"X\\", b\\u006fdy: \\"x\\"}) { clientMutationId } }"}'}
        for agent in self.AGENTS:
            for cmd in ["gh api repos/o/r/issues/1/comments --input /tmp/v.json",
                        "gh api repos/o/r/issues/1/comments --input /tmp/k.json"]:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.evaluate(cmd, agent, files.get)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertIn("MAINTAINER-VERDICT", decision.reason)
            with self.subTest(agent=agent, cmd="graphql --input"):
                decision = self.evaluate("gh api graphql --input /tmp/q.json", agent, files.get)
                self.assertEqual(decision.action, "deny")
                if agent != "reviewer":
                    self.assertIn("gh pr comment", decision.reason)

    # A gh api text field the policy reads keeps the base decision, like --body (#150): only
    # the verdict checks apply to its text. Each form with the base decision it keeps.
    READABLE_API = [
        ("gh api repos/o/r/milestones -f title=M7 -f description=d", "allow"),
        ("gh api repos/o/r/issues/1/comments -f body='x'", "allow"),
        ("gh api repos/o/r/issues/1/comments -f body=@body.md", "allow"),
        ("gh api --method=POST repos/o/r/issues/1/comments --field=body=@/tmp/v.md", "allow"),
        ("gh api repos/o/r/issues/1/comments -Fbody=@/tmp/v.md", "allow"),
        ("gh api repos/o/r/issues/1/comments -F=body=@/tmp/v.md", "allow"),
        ("gh api -X PATCH repos/o/r/issues/comments/5 --raw-field=body=x", "allow"),
        ("gh api repos/o/r/pulls/1/reviews -f 'comments[][body]=x' -f event=COMMENT", "allow"),
        ("gh api repos/o/r/pulls/1/merge -X PUT -f commit_message=x", "ask"),
        ("gh api repos/o/r/issues -f title=x", "allow"),
        ("gh api repos/o/r/issues/1/comments --input /tmp/v.json", "allow"),
        ("gh api repos/o/r/issues/1/comments --input=/tmp/k.json", "allow"),
        ("gh api repos/o/r/issues/1/comments --input - <<'EOF'\n{\"body\": \"x\"}\nEOF", "allow"),
        ("gh api repos/o/r/issues/1/comments -F body=@- <<'EOF'\nThanks.\nEOF", "allow"),
    ]

    def test_readable_api_text_fields_keep_the_base_decision(self):
        files = {"/tmp/v.md": "Thanks.\n", "/tmp/v.json": '{"body": "x\\ny"}',
                 "/tmp/k.json": '{"b\\u006fdy": "x"}'}
        for agent in (None, "implementer"):
            for cmd, base in self.READABLE_API:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent, files.get).action, base)
        # The reviewer stays read-only (template ADR 0013).
        decision = self.evaluate(self.READABLE_API[0][0], "reviewer", files.get)
        self.assertEqual(decision.action, "deny")

    def test_readable_api_text_fields_are_judged_for_verdicts(self):
        maintainer = "x\nMAINTAINER-VERDICT: APPROVE"
        files = {"/tmp/v.md": maintainer + "\n",
                 "/tmp/v.json": '{"body": "x\\nMAINTAINER-VERDICT: APPROVE"}'}
        for agent in (None, "implementer"):
            for cmd in [f"gh api repos/o/r/issues/1/comments -f 'body={maintainer}'",
                        "gh api repos/o/r/issues/1/comments -F body=@/tmp/v.md",
                        "gh api repos/o/r/issues/1/comments --input /tmp/v.json",
                        "gh api repos/o/r/milestones -f title=M7 "
                        "-f 'description=MAINTAINER-VERDICT: APPROVE'",
                        "gh api repos/o/r/issues/1/comments --input - <<'EOF'\n"
                        '{"body": "x\\nMAINTAINER-VERDICT: APPROVE"}\nEOF']:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.evaluate(cmd, agent, files.get)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("MAINTAINER-VERDICT", decision.reason)
            cmd = "gh api repos/o/r/issues/1/comments -f 'body=REVIEW-VERDICT: APPROVE'"
            with self.subTest(agent=agent, cmd=cmd):
                decision = self.evaluate(cmd, agent, files.get)
                self.assertEqual(decision.action, "deny")
                self.assertIn("REVIEW-VERDICT", decision.reason)
        # A verdict line in a field that is not text is not posted text.
        cmd = "gh api repos/o/r/labels -f 'name=REVIEW-VERDICT: APPROVE' -f color=ffffff"
        self.assertEqual(self.evaluate(cmd, "implementer", files.get).action, "allow")

    def test_api_typed_text_fields_with_placeholders_are_hidden(self):
        # gh fills {owner}, {repo}, and {branch} in a typed `-F` value (GH_REPO or the
        # current branch set them), so the policy cannot read the text it posts.
        for agent in (None, "implementer"):
            for cmd in ["GH_REPO=APPROVE/x gh api repos/o/r/issues/152/comments "
                        "-F 'body=MAINTAINER-VERDICT: {owner}'",
                        "gh api repos/o/r/issues/1/comments -F 'body=see {repo}'",
                        "gh api repos/o/r/issues/1/comments --field='body=on {branch}'"]:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.evaluate(cmd, agent, None)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("cannot read the text", decision.reason)
                    self.assertIn("--raw-field", decision.reason)
            # `-f`/`--raw-field` sends its value as is: judged as literal text. A literal
            # `{owner}` is no verdict word; a literal verdict line next to it is denied.
            cmd = "gh api repos/o/r/issues/1/comments -f 'body=MAINTAINER-VERDICT: APPROVE {owner}'"
            with self.subTest(agent=agent, cmd=cmd):
                decision = self.evaluate(cmd, agent, None)
                self.assertEqual(decision.action, "deny")
                self.assertIn("MAINTAINER-VERDICT line no longer counts", decision.reason)
            for cmd in ["gh api repos/o/r/issues/1/comments -f 'body=MAINTAINER-VERDICT: {owner}'",
                        "gh api repos/o/r/issues/1/comments -f 'body=see {owner}'",
                        "gh api repos/o/r/issues/5/sub_issues -F sub_issue_id=3"]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent, None).action, "allow")

    def test_api_writes_without_text_fields_stay_allowed(self):
        rules = '{"name": "sprint branches", "target": "branch", "rules": [{"type": "deletion"}]}'
        files = {"/abs/rules.json": rules,
                 "/abs/q.graphql": "query { viewer { login } } # mutation in a comment\n"}
        for agent in (None, "implementer"):
            for cmd in [
                "gh api repos/o/r/issues/5/sub_issues -F sub_issue_id=123",
                "gh api repos/o/r/issues/5/sub_issues -F sub_issue_id=$(gh api repos/o/r/issues/7 --jq .id)",
                "gh api -X PATCH repos/o/r -F allow_squash_merge=false -F allow_rebase_merge=false",
                "gh api -X POST repos/o/r/rulesets --input /abs/rules.json",
                "gh api -X DELETE repos/o/r/issues/5/labels/bug",
                "gh api graphql -f query='query($n:Int!){ repository(owner:\"o\", name:\"r\") { issue(number:$n) { title(arg:\"mutation\") } } }' -F n=1",
                "gh api graphql -f query='{ viewer { login } }'",
            ]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent, files.get).action, "allow")
            # A query read from a file still asks: the merge rules cannot see it.
            decision = self.evaluate("gh api graphql -F query=@/abs/q.graphql", agent, files.get)
            self.assertEqual(decision.action, "ask")

    MINIMIZE = ("gh api graphql -f query='mutation($id:ID!){minimizeComment(input:"
                "{subjectId:$id,classifier:OUTDATED}){minimizedComment{isMinimized}}}' -f id=X")

    def test_graphql_mutations_without_text_keep_their_base_decision(self):
        # Only a mutation that can carry post text is denied (#150); merges and ref writes still
        # ask, so the maintainer confirms them (AGENTS.md Section 9).
        files = {"/abs/m.graphql": "mutation { minimizeComment(input: {subjectId: \"X\", "
                                   "classifier: OUTDATED}) { clientMutationId } }\n"}
        for agent in (None, "implementer"):
            for cmd, expected in [
                (self.MINIMIZE, "allow"),
                ("gh api graphql -F query=@/abs/m.graphql", "ask"),
                ("gh api graphql -f query='mutation { mergePullRequest(input: "
                 "{pullRequestId: \"x\", mergeMethod: SQUASH}) { clientMutationId } }'", "ask"),
                ("gh api graphql -f query='mutation($p:ID!){ updateRefs(input: "
                 "{repositoryId: $p, refUpdates: []}) { clientMutationId } }' -f p=x", "ask"),
            ]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent, files.get).action, expected)

    def test_graphql_mutations_that_carry_text_are_denied(self):
        for agent in self.AGENTS:
            for cmd in [
                "gh api graphql -f query='mutation { addComment(input: {subjectId: \"X\", "
                "body: \"Thanks.\"}) { clientMutationId } }'",
                "gh api graphql -f query='mutation($b:String!){ addComment(input: "
                "{subjectId: \"X\", body: $b}) { clientMutationId } }' -f b=Thanks",
                self.MINIMIZE + " -f body=Thanks",
                self.MINIMIZE + " --raw-field=commit_message=Thanks",
            ]:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.evaluate(cmd, agent, lambda path: None)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertIn("literal absolute path", decision.reason)

    def test_a_graphql_mutation_the_policy_cannot_read_is_denied(self):
        for agent in self.AGENTS:
            for cmd, read in [
                ("gh api graphql -F query=@/abs/missing.graphql", lambda path: None),
                ("gh api graphql -F query=@mutation.graphql", None),
                (self.MINIMIZE.replace("-f id=X", '-f id="$ID"'), None),
                (self.MINIMIZE.replace("-f id=X", "-F id=@/abs/missing"), lambda path: None),
            ]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent, read).action, "deny")

    def test_a_graphql_comment_ends_at_every_line_terminator(self):
        # GraphQL ends a `#` comment at `\r`, `\n`, or `\r\n` (round 2 of #152, finding 2).
        mutation = ('mutation{addComment(input:{subjectId:"X" #%sbody:"MAINTAINER-VERDICT: '
                    'APPROVE"}){clientMutationId}}')
        files = {f"/tmp/{name}.json": json.dumps({"query": mutation % end})
                 for name, end in (("cr", "\r"), ("lf", "\n"), ("crlf", "\r\n"))}
        for agent in self.AGENTS:
            for cmd in ["gh api graphql --input /tmp/cr.json",
                        "gh api graphql --input /tmp/crlf.json",
                        "gh api graphql --input /tmp/lf.json",
                        "gh api graphql -f query='%s'" % (mutation % "\r"),
                        "gh api graphql -f query='%s'" % (mutation % "\r\n")]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent, files.get).action, "deny")
        # A comment that ends at `\r` hides nothing that sets text: the base decision holds.
        minimize = ("gh api graphql -f query='mutation{minimizeComment(input:{subjectId:\"X\" "
                    "# body: in a comment\rclassifier:OUTDATED}){clientMutationId}}'")
        for agent in (None, "implementer"):
            with self.subTest(agent=agent, cmd=minimize):
                self.assertEqual(self.evaluate(minimize, agent, files.get).action, "allow")


class StatedFormTest(unittest.TestCase):
    """#1229: a deny reason that names the form the command must take ends with
    policy.STATED_FORM_NOTE, and policy.names_form tells it apart. An agent may run the command
    once in that form (agent-delivery Section 2, A deny stops the unit); every other deny stops
    the unit. The deny-redo stop check reads the same note (gate_on_stop.py)."""

    # The two denies of the fix rounds on PR #1228 and PR #1231: a relative body path the
    # policy cannot read, and a body path built from a shell variable.
    FORMS = ["gh pr edit 1228 --body-file docs/drafts/prs/pr_1228.md",
             'gh pr edit 1231 --body-file "$D/pr_1231.md"',
             'gh pr comment 5 --body "$BODY"']

    def test_the_note_names_the_rule_and_the_second_deny(self):
        note = policy.STATED_FORM_NOTE
        self.assertTrue(note.startswith("Stated form: "), note)
        for words in ("once", "second deny", "agent-delivery Section 2"):
            with self.subTest(words=words):
                self.assertIn(words, note)

    def test_the_hidden_body_deny_names_its_form(self):
        for agent in (None, "implementer", "integrator"):
            for cmd in self.FORMS:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent, read_file=lambda path: None)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("--body-file <literal absolute path>", decision.reason)
                    self.assertTrue(decision.reason.endswith(policy.STATED_FORM_NOTE))
                    self.assertTrue(policy.names_form(decision.reason))

    def test_a_deny_that_names_no_form_is_not_marked(self):
        for cmd in ["git add .", "git merge dev", "kill 1",
                    "printf x > .cursor/hooks.json", "docker rm -f x"]:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent="implementer")
                self.assertEqual(decision.action, "deny")
                self.assertFalse(policy.names_form(decision.reason))
                self.assertNotIn("Stated form", decision.reason)

    # A line whose gh body deny is not its only objection: another deny, or an ask.
    COMPOUND = ["git add .; gh pr comment 1 --body-file rel.md",
                "printf x > .cursor/hooks.json; gh pr comment 1 --body-file rel.md",
                "gh pr comment 1 --body-file rel.md; git merge dev"]

    def test_a_line_with_another_deny_is_not_marked(self):
        for cmd in self.COMPOUND:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent="implementer",
                                           read_file=lambda path: None)
                self.assertEqual(decision.action, "deny")
                self.assertFalse(policy.names_form(decision.reason), decision.reason)
                self.assertNotIn("Stated form", decision.reason)

    def test_a_line_with_an_ask_beside_the_body_deny_is_not_marked(self):
        cmd = "gh pr comment 1 --body-file rel.md; git push origin --delete old"
        decision = policy.evaluate(cmd, {}, agent="implementer", read_file=lambda path: None)
        self.assertEqual(decision.action, "deny")
        self.assertIn("--body-file <literal absolute path>", decision.reason)
        self.assertFalse(policy.names_form(decision.reason), decision.reason)

    def test_the_body_deny_alone_on_a_compound_line_stays_marked(self):
        cmd = "gh pr comment 1 --body-file rel.md; echo done"
        decision = policy.evaluate(cmd, {}, agent="implementer", read_file=lambda path: None)
        self.assertEqual(decision.action, "deny")
        self.assertTrue(policy.names_form(decision.reason), decision.reason)

    def test_a_line_with_two_body_denies_is_not_marked(self):
        # Re-review nit of PR #1299: the stop check reads no gh command (command_key) from a
        # line with two, so the reason offers no stated form there.
        for cmd in ["gh pr comment 1 --body-file a.md; gh pr comment 2 --body-file b.md",
                    "gh pr edit 1 --body-file a.md && gh issue comment 2 --body \"$B\"",
                    'bash -c "gh pr comment 1 --body-file a.md; gh pr edit 1 --body-file b.md"']:
            for agent in (None, "implementer", "integrator"):
                with self.subTest(cmd=cmd, agent=agent):
                    decision = policy.evaluate(cmd, {}, agent=agent,
                                               read_file=lambda path: None)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("--body-file <literal absolute path>", decision.reason)
                    self.assertFalse(policy.names_form(decision.reason), decision.reason)

    def test_only_a_reason_that_ends_with_the_note_is_marked(self):
        note = policy.STATED_FORM_NOTE
        for reason, marked in ((f"Use x (template ADR 0014). {note}", True),
                               (f"Use x. {note}\n", True),
                               (f"{note} Then more words.", False),
                               ("Stated form: run it.", False),
                               ("", False), (None, False)):
            with self.subTest(reason=reason):
                self.assertEqual(policy.names_form(reason), marked)


class GhCommandTest(unittest.TestCase):
    """Every gh command is judged by its built-in name (round 2 of #152): gh's own aliases
    resolve to the command they stand for, and user aliases and extensions are denied."""

    AGENTS = (None, "implementer", "reviewer")
    MAINTAINER = {"/tmp/m.md": "MAINTAINER-VERDICT: APPROVE\n", "comment": "MAINTAINER-VERDICT: APPROVE\n",
                  "/tmp/v.md": VERDICT_FILE, "/tmp/rar.md": VERDICT_FILE,
                  "/tmp/n.md": "Thanks.\n"}

    def evaluate(self, command, agent):
        return policy.evaluate(command, {}, agent=agent, read_file=self.MAINTAINER.get)

    def test_user_aliases_and_extensions_are_denied(self):
        # Finding 1: after `gh alias set mc 'pr comment'`, `gh mc` posts what the policy
        # cannot see; an extension is a program the policy does not know.
        for agent in self.AGENTS:
            for cmd in ['gh mc 1 -b "MAINTAINER-VERDICT: APPROVE"',
                        "gh mc 1 -F /tmp/m.md",
                        "gh mc 1 -e",
                        "gh mc 1 -b Thanks",
                        "gh -R o/r mc 1 -b Thanks",
                        "gh --repo=o/r mc 1",
                        "gh co 1",
                        "gh my-extension run",
                        "gh __complete pr comment 1"]:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.evaluate(cmd, agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertIn("aliases and extensions", decision.reason)

    def test_unknown_subcommands_of_posting_groups_are_denied(self):
        for agent in self.AGENTS:
            for cmd in ["gh pr frobnicate 1 -b Thanks",
                        'gh pr -b "MAINTAINER-VERDICT: APPROVE" comment 1',
                        "gh issue bogus 1",
                        "gh release bogus v1",
                        "gh gist bogus",
                        "gh discussion bogus 1"]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent).action, "deny")

    def test_alias_and_extension_management_asks_or_is_denied(self):
        for cmd in ["gh alias set mc 'pr comment'",
                    "gh alias set --shell mc 'gh pr comment \"$1\"'",
                    "gh alias import aliases.yml",
                    "gh alias delete mc",
                    "gh extension install o/gh-x",
                    "gh ext install o/gh-x",
                    "gh extensions upgrade --all",
                    "gh extension exec x",
                    "gh extension create x",
                    "gh extension browse"]:
            for agent, expected in ((None, "ask"), ("implementer", "deny"),
                                    ("reviewer", "deny")):
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent).action, expected)

    def test_builtin_aliases_resolve_to_their_command(self):
        # Finding 3: `new` is `create`, so its hidden-text forms are denied.
        for agent in self.AGENTS:
            for cmd in ["gh pr new -e",
                        "gh pr new --base dev --body \"$(cat x)\"",
                        "gh issue new -T bug",
                        "gh issue new -t x --editor",
                        "gh release new v1 --generate-notes",
                        "gh pr new --base dev -t x --body-file /tmp/m.md"]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent).action, "deny")
        # A literal body file under `new` is read like one under `create`.
        cmd = "gh pr new --base dev -t x --body-file /tmp/v.md"
        for agent in (None, "implementer"):
            with self.subTest(agent=agent, cmd=cmd):
                decision = self.evaluate(cmd, agent)
                self.assertEqual(decision.action, "deny")
                self.assertIn("REVIEW-VERDICT", decision.reason)
        for agent in (None, "implementer"):
            for cmd, expected in [("gh pr new --base dev -t x --body-file /tmp/n.md", "allow"),
                                  ("gh issue new -t x -F /tmp/n.md", "allow"),
                                  ("gh release new v1 --notes-file /tmp/n.md", "ask"),
                                  ("gh -R o/r release new v1 -F /tmp/n.md", "ask")]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent).action, expected)
        self.assertEqual(policy.command_segments("gh pr new --title x"),
                         ["gh pr create --title x"])
        self.assertEqual(policy.command_segments("gh cs ls"), ["gh codespace list"])
        self.assertEqual(policy.command_segments("gh gist new -"), ["gh gist create -"])

    def test_options_before_the_subcommand_are_read(self):
        # gh (cobra) finds the subcommand past options, and parses those options too.
        for agent in self.AGENTS:
            for cmd in ["gh pr -F /tmp/m.md comment 1",
                        "gh pr --body='MAINTAINER-VERDICT: APPROVE' comment 1",
                        "gh pr -F comment comment 1",
                        "gh pr -e comment 1"]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent).action, "deny")
        for cmd in ["gh pr -R o/r merge 1", "gh pr --repo o/r merge 1"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd, None).action, "ask")

    def test_reads_stay_allowed_for_the_reviewer(self):
        for cmd in ["gh --version", "gh version", "gh alias list", "gh alias ls", "gh pr ls",
                    "gh issue ls --label bug", "gh help pr", "gh pr view 3 --help",
                    "gh pr review 3 --comment -F/tmp/rar.md",
                    "gh pr review 3 --comment --body-file /tmp/rar.md",
                    "gh pr review 3 -cF /tmp/rar.md",
                    "gh pr review 3 --body-file /tmp/rar.md --comment"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd, "reviewer").action, "allow")
        self.assertEqual(policy.verdict_records("gh pr review 3 --comment -F/tmp/rar.md",
                                                self.MAINTAINER.get),
                         [("APPROVE", "abc1234def56")])
        for cmd in ["gh pr review 3 -F/tmp/rar.md -a", "gh pr review 3 -caF/tmp/rar.md",
                    "gh pr review 3 --comment -r -b x", "gh pr co 3", "gh pr new -t x"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd, "reviewer").action, "deny")


# Verdict lines built here so no line of this file starts with a marker (#156).
MAINTAINER_LINES = "\n".join(["MAINTAINER-VERDICT" + ": APPROVE", "REVIEWED-HEAD: abc1234def56"])
REVIEW_LINES = "\n".join(["REVIEW-VERDICT" + ": APPROVE", "REVIEWED-HEAD: abc1234def56"])


class BraceWordTest(unittest.TestCase):
    """The policy reads the words bash makes: a brace that forms no expansion is an ordinary
    character, and a brace expansion makes the words bash makes of it (#156)."""

    AGENTS = (None, "implementer", "reviewer")
    FILES = {"/tmp/body.md": "Thanks.\n", "/tmp/v.md": MAINTAINER_LINES + "\n"}

    def evaluate(self, command, agent):
        return policy.evaluate(command, {}, agent=agent, read_file=self.FILES.get)

    def test_the_bypasses_of_156_are_denied_for_every_caller(self):
        for cmd in ['gh pr comment 1 --body x{}"\n' + MAINTAINER_LINES + '"',
                    'gh api repos/o/r/issues/1/comments -f body=x{}"\n' + REVIEW_LINES + '"',
                    "gh api repos/o/r/issues/1/comments -F body={owner}"]:
            for agent in self.AGENTS:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent).action, "deny")

    def test_braces_that_form_no_expansion_stay_in_the_word(self):
        for cmd, words in {
            "gh pr comment 1 --body x{}y": ["gh", "pr", "comment", "1", "--body", "x{}y"],
            "gh api x -F body={owner}": ["gh", "api", "x", "-F", "body={owner}"],
            "echo { a{b} } {} x}": ["echo", "{", "a{b}", "}", "{}", "x}"],
            "echo {a,b": ["echo", "{a,b"],
            'echo {"a,b"} {a\\,b} ${x,y}': ["echo", "{a,b}", "{a,b}", "${x,y}"],
            "echo {a..1} {1.5..3} {a..c..}": ["echo", "{a..1}", "{1.5..3}", "{a..c..}"],
        }.items():
            with self.subTest(cmd=cmd):
                self.assertEqual([c.words for c in policy._commands(cmd)], [tuple(words)])
        # Bash does not brace-expand a leading assignment.
        self.assertEqual(policy._commands("X={a,b} Y=1 echo {a,b}")[0].prefix, ("X={a,b}", "Y=1"))

    def test_brace_expansions_make_the_words_bash_makes(self):
        # Each expected list is what bash 5 prints for the same words.
        for cmd, words in {
            "echo {a,b}": ["a", "b"],
            "echo x{a,\"b c\"}y": ["xay", "xb cy"],
            "echo a{b,{c,d}}e {a,b}{1,2}": ["abe", "ace", "ade", "a1", "a2", "b1", "b2"],
            "echo {{a,b} {a,b}} x{a{b,c}": ["{a", "{b", "a}", "b}", "x{ab", "x{ac"],
            "echo {,} {a,} {'',x} \\${a,b}": ["a", "", "x", "$a", "$b"],
            "echo {1..3} {-01..2} {1..010..3}": ["1", "2", "3", "-01", "000", "001", "002",
                                                 "001", "004", "007", "010"],
            "echo {9..-9..4} {1..2..-1} {a..e..2} {Z..b}": [
                "9", "5", "1", "-3", "-7", "1", "2", "a", "c", "e",
                "Z", "[", "\\", "]", "^", "_", "`", "a", "b"],
            "echo x={a,b}": ["x=a", "x=b"],
        }.items():
            with self.subTest(cmd=cmd):
                self.assertEqual([c.words for c in policy._commands(cmd)],
                                 [tuple(["echo"] + words)])

    def test_reserved_braces_still_group_commands(self):
        for cmd in ["{ gh pr merge 1; }", "{ gh pr merge 1; }>/dev/null",
                    "if true; then { gh pr merge 1; }; fi",
                    "{ for b in x; do gh pr merge 1; done }",
                    "f() { gh pr merge 1; }; f", "function f { gh pr merge 1; }; f",
                    "time { gh pr merge 1; }", "! { gh pr merge 1; }"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd, None).action, "ask")

    def test_quoted_braces_are_read_and_allowed(self):
        comments = ["gh pr comment 1 --body 'x{}'", 'gh pr comment 1 --body "a {x} b"',
                    "gh pr comment 1 --body '{owner}'", "gh pr comment 1 --body x{}",
                    "gh pr comment 1 --body-file /tmp/body.md"]
        # A reviewer may not write through gh api at all (template ADR 0013).
        api = ["gh api repos/o/r/issues/1/comments -f 'body={}'",
               'gh api repos/o/r/issues/1/comments -f "body={x} and {owner}"',
               "gh api repos/o/r/issues/1/comments -f body={owner}",
               "gh api repos/{owner}/{repo}/pulls/1/comments -f body=x"]
        for agent in self.AGENTS:
            for cmd in comments + (api if agent != "reviewer" else []):
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent).action, "allow")
        cmd = 'gh pr comment 1 --body "x{}\n' + MAINTAINER_LINES + '"'
        self.assertEqual(policy._posts(cmd, None), (["x{}\n" + MAINTAINER_LINES], None))

    def test_brace_expansions_in_posts_are_denied(self):
        for cmd in ["gh pr comment 1 --body {a,b}", "gh pr comment 1 --body x{1..2}",
                    "gh pr comment 1 --body-file /tmp/{body,v}.md",
                    "gh pr comment 1 --body-file /tmp/{v,}.md",
                    "gh pr comment 1 {--body-file,/tmp/v.md}",
                    # Past the policy's limit on words, a command is not parsed.
                    "gh pr comment 1 {--body-file,/tmp/v.md}" + "{,}" * 14,
                    "gh pr comment 1 -F/tmp/{v,v}.md",
                    "gh api repos/o/r/issues/1/comments -f body={a,b}",
                    "gh api repos/o/r/issues/1/comments {-F,body=@/tmp/v.md}",
                    "gh api repos/o/r/issues/1/comments -F body=@/tmp/{v,x}.md"]:
            for agent in self.AGENTS:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.evaluate(cmd, agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertIn("cannot read the text", decision.reason)

    def test_brace_expansions_do_not_hide_a_command(self):
        # Before #156 the policy cut these words at each brace, so none of them was judged.
        for cmd, expected in {"git {merge,feat}": "deny", "gh pr {merge,1}": "ask",
                              "{gh,pr,merge} 1": "ask", "git push origin {x,main}": "ask",
                              "docker {stop,web}": "deny",
                              "{bash,-s} <<'EOF'\ngh pr merge 1\nEOF": "ask"}.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd, None).action, expected)
        for cmd in ["sudo {-u,x} gh pr comment 1 --body-file /tmp/v.md",
                    "git {push,origin,x}", "gh pr {close,1}"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd, "reviewer").action, "deny")


# The cost test classes measure how the policy's work scales: the slow tier (#1617), which runs
# on every change to .agents/policy/.
@slow
class BraceCostTest(unittest.TestCase):
    """Brace matching and expansion are linear in the command, and a word past the expansion
    limits is not parsed, so a long command never runs the hook past its timeout (#156).

    The policy counts the steps of that work in `policy._brace_steps`, and these tests bound
    the count, not the seconds (#321): a fixed 1.0 s bound, even as the best of three runs
    (#280), failed on loaded shared runners where every run was slow (1.20 to 1.46 s)."""

    AGENTS = (None, "implementer", "reviewer")
    FILES = {"/tmp/v.md": MAINTAINER_LINES + "\n"}

    # Brace-heavy commands as a function of a repeat count n, each about 100 KB at n = 50,000:
    # the shapes of #156, and words that reach each expansion limit (_BRACE_LIMIT words,
    # _BRACE_DEPTH nesting, _BRACE_CHARACTERS written).
    SHAPES = {
        "open": lambda n: "echo x " + "{" * (2 * n),
        "close": lambda n: "echo x " + "}" * (2 * n),
        "open words": lambda n: "echo x " + "{ " * n,
        "open lists": lambda n: "echo x " + "{a," * (2 * n // 3),
        "balanced": lambda n: "echo " + "{" * n + "}" * n,
        "sequences": lambda n: "echo x" + "{1..1}" * (n // 3),
        "lists": lambda n: "echo " + "{a,b}" * (2 * n // 5),
        "empty lists": lambda n: "echo " + "{,}" * (2 * n // 3),
        "parameter": lambda n: "echo ${" + "{a,b}" * (2 * n // 5) + "}",
        "word limit": lambda n: "echo " + "{a,b}" * 13 + "{1..9}" + "x" * n,
        "depth limit": lambda n: "echo " + "{a," * 40 + "b" + "}" * 40 + " x" * n,
        "character limit": lambda n: "echo " + "{a,b}" * 13 + "y" * (2 * n),
        "nested lists": lambda n: "echo " + ("{a," * 8 + "b" + "}" * 8 + " ") * (n // 13),
        # One ANSI-C string is one fragment of _split however long it is, and every `{` after
        # it asks _reserved_brace whether it opens a group (#321): a fixed string, and one
        # that grows with the braces.
        "ansi-c words": lambda n: "echo $'" + "A" * 50_000 + "' " + "{ " * n,
        "growing ansi-c words": lambda n: "echo $'" + "A" * n + "' " + "{ " * n,
    }
    SIZE = 25_000
    # The steps per byte a command may take. The policy takes at most about 132, on a line of
    # `{ ` words (after a long `$'...'` string or not), where each brace reads up to
    # _RESERVED_SCAN fragments to find the first words; every other shape takes under 35. The bound keeps a 5x margin over the most,
    # and a quadratic count passes it from a few thousand bytes on. The doubling check alone
    # misses work that grows with one part of the command times another part of fixed size
    # (each `{` re-reading the same long string of "ansi-c words"): this bound catches it.
    STEPS_PER_BYTE = 700
    # The steps any command may take beyond its linear share: a word that reaches the
    # character limit writes up to _BRACE_CHARACTERS before the policy stops.
    SLACK = 2 * policy._BRACE_CHARACTERS
    # The PreToolUse hook's timeout in .claude/settings.json. The timed checks guard that
    # timeout, not a speed, and read this process's CPU time, not the wall clock (#1457): a
    # loaded host stretches the wall clock (1.46 s here once, 12.4 s for ChainCopyTest's
    # long chains, #1407), not the work the policy does.
    HOOK_TIMEOUT = next(
        hook["timeout"]
        for entry in json.loads((Path(__file__).resolve().parents[3] / ".claude"
                                 / "settings.json").read_text())["hooks"]["PreToolUse"]
        for hook in entry["hooks"] if "adapter_claude.py" in hook["command"])

    def steps(self, command, agent=None):
        """Judge the command: its decision and the brace steps the policy took for it."""
        policy._brace_steps = 0
        decision = policy.evaluate(command, {}, agent=agent, read_file=self.FILES.get)
        return decision, policy._brace_steps

    def assertLinear(self, make, n, count):
        """The steps `count` gives for make(2 * n) are at most twice those of make(n) plus
        SLACK, and at most STEPS_PER_BYTE per byte plus SLACK."""
        small, large = make(n), make(2 * n)
        few, many = count(small), count(large)
        label = f"{large[:20]!r} ({len(small)} then {len(large)} bytes)"
        self.assertLessEqual(many, 2 * few + self.SLACK,
                             f"{label} took {few} then {many} brace steps: not linear")
        self.assertLessEqual(many, self.STEPS_PER_BYTE * len(large) + self.SLACK,
                             f"{label} took {many} brace steps: over "
                             f"{self.STEPS_PER_BYTE} per byte")

    def test_brace_work_is_linear_in_the_command(self):
        # The count covers only the brace functions, not _split, the lexer, or the rules, so
        # the whole evaluation of each largest command is also timed: a quadratic elsewhere
        # in evaluate still fails here. The bound is the CPU time of half the hook's timeout,
        # as ChainCopyTest's long chains have (#1475): the slowest shape, "growing ansi-c
        # words" for the reviewer, takes about 0.56 s of CPU, so the bound keeps a margin of
        # about 9x, while an evaluation that would time the hook out still fails it.
        for name, make in self.SHAPES.items():
            for agent in self.AGENTS:
                with self.subTest(shape=name, agent=agent):
                    seconds = []

                    def count(cmd):
                        start = time.process_time()
                        steps = self.steps(cmd, agent)[1]
                        seconds.append(time.process_time() - start)
                        return steps

                    self.assertLinear(make, self.SIZE, count)
                    self.assertLess(seconds[-1], self.HOOK_TIMEOUT / 2,
                                    f"{name} at {len(make(2 * self.SIZE))} bytes took "
                                    f"{seconds[-1]:.3f} s of CPU time: over half the hook "
                                    f"timeout of {self.HOOK_TIMEOUT} s")

    # The tests that time a judgement against the hook's timeout.
    TIMED = ("test_brace_work_is_linear_in_the_command",
             "test_a_post_after_a_long_brace_line_is_denied_in_time")

    @staticmethod
    def run_with_clock(case, names, clock, **attributes):
        """Run the tests `names` of `case` with `clock` reading 12.4 s more on each call, as
        slow as a loaded host once made the wall clock (#1407), and `attributes` set on
        `case` to keep the run short; return their failures and errors."""
        readings = []

        def slow():
            readings.append(None)
            return 12.4 * len(readings)

        result = unittest.TestResult()
        with mock.patch.multiple(case, **attributes), mock.patch(clock, slow):
            for name in names:
                case(name).run(result)
        return result.failures + result.errors

    def test_host_load_alone_does_not_fail_the_timed_checks(self):
        # A loaded host stretches the wall clock, not the CPU time the policy takes (#1457).
        for clock in ("time.monotonic", "time.perf_counter"):
            with self.subTest(clock=clock):
                self.assertEqual(self.run_with_clock(BraceCostTest, self.TIMED, clock,
                                                     SIZE=200), [])

    def test_a_slow_judgement_still_fails_the_timed_checks(self):
        for name in self.TIMED:
            with self.subTest(test=name):
                self.assertNotEqual(self.run_with_clock(BraceCostTest, (name,),
                                                        "time.process_time", SIZE=200), [])

    def test_the_policy_counts_its_brace_work(self):
        # A count that stays at zero would pass every linearity check.
        for name in ("open", "balanced", "lists", "open words"):
            with self.subTest(shape=name):
                cmd = self.SHAPES[name](1000)
                self.assertGreaterEqual(self.steps(cmd)[1], cmd.count("{"))

    def test_counting_changes_no_decision(self):
        cmd = self.SHAPES["lists"](100) + "\ngit {merge,x}"
        policy._brace_steps = 0
        first = policy.evaluate(cmd, {})
        policy._brace_steps = 10 ** 9
        self.assertEqual(policy.evaluate(cmd, {}), first)
        self.assertEqual(first.action, "deny")

    def test_a_quadratic_brace_match_fails_the_linearity_check(self):
        # A matcher that scanned the rest of the word for each character's match.
        pairs = policy._brace_pairs

        def quadratic(chars):
            policy._brace_steps += len(chars) * (len(chars) + 1) // 2
            return pairs(chars)

        policy._brace_pairs = quadratic
        try:
            for name in ("open", "open lists", "lists"):
                with self.subTest(shape=name):
                    with self.assertRaisesRegex(AssertionError, "brace steps"):
                        self.assertLinear(self.SHAPES[name], self.SIZE,
                                          lambda cmd: self.steps(cmd)[1])
        finally:
            policy._brace_pairs = pairs

    def test_a_quadratic_or_exponential_count_fails_the_linearity_check(self):
        for name, count in [("quadratic", lambda cmd: len(cmd) ** 2),
                            ("exponential", lambda cmd: 2 ** (len(cmd) // 1000))]:
            with self.subTest(count=name):
                with self.assertRaisesRegex(AssertionError, "brace steps"):
                    self.assertLinear(self.SHAPES["lists"], self.SIZE, count)

    def test_a_command_that_is_no_assigning_builtin_is_lexed_once(self):
        # Only a builtin that reads its own arguments (`declare '>' x`) needs a second lexing
        # of the raw text to find its quoted redirection words (#264).
        lexed, lex = [], policy._lex

        def counted(text, *args, **kwargs):
            lexed.append(text)
            return lex(text, *args, **kwargs)

        policy._lex = counted
        try:
            for cmd, times in [("echo x " + "{a,b}" * 200, 1), ("ls -la", 1),
                               ("declare '>' x", 2), ("printf -v x y", 2)]:
                with self.subTest(cmd=cmd[:20]):
                    lexed.clear()
                    policy.evaluate(cmd, {})
                    self.assertEqual(lexed.count(cmd), times)
        finally:
            policy._lex = lex

    def test_a_post_after_a_long_brace_line_is_denied_in_time(self):
        def make(n):
            return "echo x " + "{" * (2 * n) + "\ngh pr comment 1 --body-file /tmp/v.md"

        cmd = make(2 * self.SIZE)
        for agent in self.AGENTS:
            with self.subTest(agent=agent):
                self.assertLinear(make, self.SIZE, lambda c: self.steps(c, agent)[1])
                # CPU time, bound to half the hook timeout as the brace shapes are: this line
                # takes about 0.33 s of CPU for the reviewer, the most of the three agents.
                start = time.process_time()
                decision = self.steps(cmd, agent)[0]
                seconds = time.process_time() - start
                self.assertEqual(decision.action, "deny")
                self.assertLess(seconds, self.HOOK_TIMEOUT / 2,
                                f"{len(cmd)} bytes (agent={agent}) took {seconds:.3f} s of CPU "
                                f"time: over half the hook timeout of {self.HOOK_TIMEOUT} s")

    def test_deep_nesting_is_not_parsed_and_raises_nothing(self):
        deep = "{a," * 2000 + "b" + "}" * 2000
        self.assertIsNone(policy._lex("echo " + deep))
        self.assertIsNone(policy._lex("echo " + "{a,b}" * 2000))
        for agent in self.AGENTS:
            with self.subTest(agent=agent):
                decision = policy.evaluate("gh pr comment 1 --body x" + deep, {}, agent=agent)
                self.assertEqual(decision.action, "deny")
                self.assertEqual(policy.evaluate("git {merge,x}" + deep, {}, agent=agent).action,
                                 "deny")
        # Within the limits, a nested list expands as bash expands it.
        self.assertEqual(policy._shell_words("echo " + "{a," * 8 + "b" + "}" * 8),
                         ["echo"] + ["a"] * 8 + ["b"])


@slow
class SubscriptCostTest(unittest.TestCase):
    """_split asks at each `[` after a name whether it opens an array subscript (`A[x;y]=1`),
    and the answer depends on the whole simple command so far. It is read once, left to
    right, so the work is linear in the command (#356); before, each `[` lexed and brace
    expanded the command again, about 4x the work per doubling of one word (`x[]x[]...`).

    The policy counts the characters its lexer reads in `policy._lex_steps`, beside the
    brace steps of BraceCostTest, and these tests bound both counts, not the seconds."""

    AGENTS = (None, "reviewer")
    PUSH = "g" + "it push origin main"
    # Words full of `[` after a name, each as a function of its size in bytes: one word, the
    # same word after a brace expansion, quoted, or with an expansion, and many assignments.
    SHAPES = {
        "one word": lambda n: "x[]" * (n // 3),
        "after a command": lambda n: "echo " + "x[]" * (n // 3),
        "assignments": lambda n: "a[x]=1 " * (n // 7) + "echo",
        "braced word": lambda n: "{a,b}" + "x[]" * (n // 3),
        "expanding word": lambda n: "x[]$" * (n // 4),
        "quoted word": lambda n: 'x[]""' * (n // 5),
        "keywords": lambda n: "if " * (n // 6) + "x[]" * (n // 6),
    }
    SIZE = 2000
    # The steps per byte and the fixed steps a command may take: the lexer reads each
    # simple command a few times per evaluation (normalizing it, checking its braces, and
    # the reviewer's allowlist), and brace matching reads each word twice.
    STEPS_PER_BYTE = 40
    SLACK = 2000

    def steps(self, command, agent=None):
        """Judge the command: its decision, and the brace and lexer steps it took."""
        policy._brace_steps = policy._lex_steps = 0
        decision = policy.evaluate(command, {}, agent=agent)
        return decision, policy._brace_steps + policy._lex_steps

    def test_subscript_detection_is_linear_in_the_word(self):
        for name, make in self.SHAPES.items():
            for agent in self.AGENTS:
                with self.subTest(shape=name, agent=agent):
                    small, large = make(self.SIZE), make(2 * self.SIZE)
                    # The CPU time of both judgements, bound to half the hook timeout as
                    # BraceCostTest's shapes are (#1475): the slowest pair, "keywords" for
                    # the reviewer, takes about 0.06 s of CPU, so host load alone does not
                    # fail it (#1457), while work that would time the hook out still does.
                    start = time.process_time()
                    few, many = self.steps(small, agent)[1], self.steps(large, agent)[1]
                    seconds = time.process_time() - start
                    label = f"{large[:20]!r} ({len(small)} then {len(large)} bytes)"
                    self.assertLessEqual(many, 2 * few + self.SLACK,
                                         f"{label} took {few} then {many} steps: not linear")
                    self.assertLessEqual(many, self.STEPS_PER_BYTE * len(large) + self.SLACK,
                                         f"{label} took {many} steps: over "
                                         f"{self.STEPS_PER_BYTE} per byte")
                    self.assertLess(seconds, BraceCostTest.HOOK_TIMEOUT / 2,
                                    f"{label} took {seconds:.3f} s of CPU time: over half the "
                                    f"hook timeout of {BraceCostTest.HOOK_TIMEOUT} s")

    # The test that times its judgements against the hook's timeout.
    TIMED = ("test_subscript_detection_is_linear_in_the_word",)

    def test_host_load_alone_does_not_fail_the_timed_check(self):
        # A loaded host stretches the wall clock, not the CPU time the policy takes (#1457).
        for clock in ("time.monotonic", "time.perf_counter"):
            with self.subTest(clock=clock):
                self.assertEqual(BraceCostTest.run_with_clock(SubscriptCostTest, self.TIMED,
                                                              clock, SIZE=200), [])

    def test_a_slow_judgement_still_fails_the_timed_check(self):
        self.assertNotEqual(BraceCostTest.run_with_clock(
            SubscriptCostTest, self.TIMED, "time.process_time", SIZE=200), [])

    def test_a_long_word_hides_no_command(self):
        for name, make in self.SHAPES.items():
            for agent, action in [(None, "ask"), ("reviewer", "deny")]:
                with self.subTest(shape=name, agent=agent):
                    cmd = make(2 * self.SIZE) + "; " + self.PUSH
                    self.assertEqual(self.steps(cmd, agent)[0].action, action)
                    self.assertEqual(policy._split(cmd)[0][-1], self.PUSH)

    def test_subscripts_split_as_before(self):
        # Subscripts in assignment position keep blanks and control operators in the word;
        # anywhere else, or after a word that ends the assignments, they do not. These
        # splits and decisions are the ones the policy made before #356.
        push = self.PUSH
        cases = {
            f"A[x; {push}; y]=1 ls": [f"A[x; {push}; y]=1 ls"],
            f"A[a[1]; {push}; y]=1 ls": [f"A[a[1]; {push}; y]=1 ls"],
            f"A[\"x;y\"]=1; {push}": ['A["x;y"]=1', push],
            f"A['];{push};[']=1 ls": [f"A['];{push};[']=1 ls"],
            f"A[$'x]'; {push}; y]=1 ls": [f"A[$'x]'; {push}; y]=1 ls"],
            f"A[$'\\''; {push}; y]=1 ls": [f"A[$'\\''; {push}; y]=1 ls"],
            f"A[{{a,b}}; {push}; y]=1 ls": [f"A[{{a,b}}; {push}; y]=1 ls"],
            f"A[x]=1 B[y; {push}; y]=2 ls": [f"A[x]=1 B[y; {push}; y]=2 ls"],
            f"a[x]+=1 b[ ; {push}; ]=1": [f"a[x]+=1 b[ ; {push}; ]=1"],
            f"_[x; {push}; y]=1": [f"_[x; {push}; y]=1"],
            f"if A[x; {push}; y]=1; then ls; fi": [f"if A[x; {push}; y]=1", "then ls", "fi"],
            f"A[x\n{push}\ny]=1": [f"A[x\n{push}\ny]=1"],
            f"A[`x`; {push}; y]=1": [f'A[""; {push}; y]=1'],
            f"A[$(x); {push}; y]=1": [f'A[""; {push}; y]=1'],
            f"echo A[x; {push}; y]=1": ["echo A[x", push, "y]=1"],
            f"declare -A m; m[a b]=1; {push}": ["declare -A m", "m[a b]=1", push],
            f"declare m[x; {push}; y]=1": ["declare m[x", push, "y]=1"],
            f"x[]x[]; {push}": ["x[]x[]", push],
            f"x[]x[]x[ ; {push}; ]": ["x[]x[]x[", push, "]"],
            f"{{a,b}}x[]x[]; {push}": ["{a,b}x[]x[]", push],
            f"a=b[c; {push}; y]": ["a=b[c", push, "y]"],
            f"a[x]=b[c; {push}; y]=d": ["a[x]=b[c", push, "y]=d"],
            f"A[x]=1 \"b\"[; {push}; y]=1": ['A[x]=1 "b"[', push, "y]=1"],
            f"A\\[x; {push}; y]=1": ["A\\[x", push, "y]=1"],
            f"A$B[x; {push}; y]=1": ["A$B[x", push, "y]=1"],
            f"9A[x; {push}; y]=1": ["9A[x", push, "y]=1"],
            f"a{{,}}[x; {push}; y]=1": ["a{,}[x", push, "y]=1"],
            f"A[x]=1 # c[; {push}; y]": ["A[x]=1"],
            # A word whose brace expansion is no assignment ends the assignments, though
            # its unexpanded text is one; and so does a word after a carriage return.
            f"if x[{{[,]}}]=1 z=a[ y[a; {push}; y]=2":
                ["if x[{[,]}]=1 z=a[ y[a", push, "y]=2"],
            f"a\r#x b[c; {push}; y]=1": ["a\r#x b[c", push, "y]=1"],
        }
        for cmd, segments in cases.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._split(cmd)[0], segments)
                action = "ask" if push in segments else "allow"
                self.assertEqual(policy.evaluate(cmd, {}).action, action)
                self.assertEqual(policy.evaluate(cmd, {}, agent="reviewer").action, "deny")


class LexOnceTest(unittest.TestCase):
    """One evaluation lexes each simple command once (#342). Normalizing it, checking its
    braces, the reviewer's allowlist, and the marked parse of a gh command each read its
    words; before, each lexed it again, and on a long line every lexing builds one
    (char, quoted) pair per character."""

    COMMANDS = {
        "braces after a string": "echo $'" + "A" * 3000 + "' " + "{ " * 3000,
        "plain words": "echo " + "a " * 3000,
        "gh": "gh pr view 12 --json headRefOid " + "x " * 3000,
        "two commands": "ls " + "a " * 1500 + "&& cat " + "b " * 1500,
    }

    def test_each_simple_command_is_lexed_once(self):
        for name, cmd in self.COMMANDS.items():
            for agent in (None, "implementer", "reviewer"):
                with self.subTest(command=name, agent=agent):
                    policy._lex_steps = 0
                    policy.evaluate(cmd, {}, agent=agent)
                    self.assertLessEqual(policy._lex_steps, len(cmd) + 100)

    def test_lexing_once_changes_no_decision(self):
        # The words are kept for one evaluation only, and a caller gets its own list.
        cmd = "echo {a,b}; git {merge,x}"
        words = policy._lex_words("echo {a,b}")
        words.append("changed")
        self.assertEqual(policy._lex_words("echo {a,b}"), [
            ("echo", False, "echo", False), ("a", True, "a", False), ("b", True, "b", False)])
        for agent in (None, "reviewer"):
            with self.subTest(agent=agent):
                self.assertEqual(policy.evaluate(cmd, {}, agent=agent).action, "deny")


@slow
class UnwrapCostTest(unittest.TestCase):
    """_unwrap_parts reads the leading assignments, keywords, redirections, and wrappers of a
    simple command once, left to right, so the work is linear in their number (#360); before,
    each of them copied the words left after it, about 4x the work per doubling of a line of
    `a[x]=1` words. The environment check of a read-only agent reads them the same way.

    The policy counts the words those walks read or copy in `policy._unwrap_steps`, beside
    the brace and lexer steps, and these tests bound the count, not the seconds."""

    AGENTS = (None, "implementer", "reviewer")
    PUSH = "g" + "it push origin main"
    STATUS = "g" + "it status"
    # Leading words as a function of the size in bytes of the line before its command: each
    # kind of word _unwrap_parts drops, alone or with the options and values it takes.
    SHAPES = {
        "subscript assignments": lambda n: "a[x]=1 " * (n // 7),
        "assignments": lambda n: "A=1 " * (n // 4),
        "quoted assignments": lambda n: "A='x y' " * (n // 8),
        "substituted assignments": lambda n: "A=$(x) " * (n // 7),
        "redirections": lambda n: ">a " * (n // 3),
        "keywords": lambda n: "if " * (n // 3),
        "env": lambda n: "env " * (n // 4),
        "env assignments": lambda n: "env A=1 " * (n // 8),
        "env split strings": lambda n: "env -S A=1 " * (n // 11),
        "sudo": lambda n: "sudo -u x " * (n // 10),
        "nice": lambda n: "nice -n 1 " * (n // 10),
        "timeout": lambda n: "timeout 1 " * (n // 10),
        "command": lambda n: "command " * (n // 8),
        "stdbuf": lambda n: "stdbuf -o0 " * (n // 11),
        "mixed": lambda n: "A=1 if >a nice env B=2 " * (n // 23),
    }
    SIZE = 4000
    # Each word is read once by its step and once more where it is copied to the prefix or
    # the command; a step costs one more word at most.
    STEPS_PER_BYTE = 3
    SLACK = 100

    def steps(self, command, agent=None):
        """Judge the command: its decision and the unwrapping steps the policy took."""
        policy._unwrap_steps = 0
        decision = policy.evaluate(command, {}, agent=agent)
        return decision, policy._unwrap_steps

    def test_unwrapping_is_linear_in_the_leading_words(self):
        for name, make in self.SHAPES.items():
            for agent in self.AGENTS:
                with self.subTest(shape=name, agent=agent):
                    small, large = make(self.SIZE) + "ls", make(2 * self.SIZE) + "ls"
                    # The CPU time of both judgements, bound to half the hook timeout as
                    # BraceCostTest's shapes are (#1475): the slowest pair, "env" for the
                    # reviewer, takes about 0.78 s of CPU, so host load alone does not fail
                    # it (#1457), while work that would time the hook out still does.
                    start = time.process_time()
                    few, many = self.steps(small, agent)[1], self.steps(large, agent)[1]
                    seconds = time.process_time() - start
                    label = f"{large[:20]!r} ({len(small)} then {len(large)} bytes)"
                    self.assertLessEqual(many, 2 * few + self.SLACK,
                                         f"{label} took {few} then {many} steps: not linear")
                    self.assertLessEqual(many, self.STEPS_PER_BYTE * len(large) + self.SLACK,
                                         f"{label} took {many} steps: over "
                                         f"{self.STEPS_PER_BYTE} per byte")
                    self.assertLess(seconds, BraceCostTest.HOOK_TIMEOUT / 2,
                                    f"{label} took {seconds:.3f} s of CPU time: over half the "
                                    f"hook timeout of {BraceCostTest.HOOK_TIMEOUT} s")

    # The test that times its judgements against the hook's timeout.
    TIMED = ("test_unwrapping_is_linear_in_the_leading_words",)

    def test_host_load_alone_does_not_fail_the_timed_check(self):
        # A loaded host stretches the wall clock, not the CPU time the policy takes (#1457).
        for clock in ("time.monotonic", "time.perf_counter"):
            with self.subTest(clock=clock):
                self.assertEqual(BraceCostTest.run_with_clock(UnwrapCostTest, self.TIMED,
                                                              clock, SIZE=200), [])

    def test_a_slow_judgement_still_fails_the_timed_check(self):
        self.assertNotEqual(BraceCostTest.run_with_clock(
            UnwrapCostTest, self.TIMED, "time.process_time", SIZE=200), [])

    def test_the_environment_check_is_linear(self):
        # A read-only agent's line that runs git is checked for environment changes, which
        # reads the leading keywords and wrappers again.
        for name in ("keywords", "env", "nice", "timeout", "command"):
            with self.subTest(shape=name):
                make = self.SHAPES[name]
                small = make(self.SIZE) + self.STATUS
                large = make(2 * self.SIZE) + self.STATUS
                policy._unwrap_steps = 0
                policy._environment_change(small)
                few = policy._unwrap_steps
                policy._unwrap_steps = 0
                policy._environment_change(large)
                many = policy._unwrap_steps
                self.assertLessEqual(many, 2 * few + self.SLACK, f"{few} then {many} steps")

    def test_the_policy_counts_its_unwrapping(self):
        # A count that stays at zero would pass every linearity check.
        for name, make in self.SHAPES.items():
            with self.subTest(shape=name):
                cmd = make(1000) + "ls"
                self.assertGreaterEqual(self.steps(cmd)[1], len(make(1000).split()))

    def test_a_long_prefix_hides_no_command(self):
        for name, make in self.SHAPES.items():
            for agent, action in [(None, "ask"), ("reviewer", "deny")]:
                with self.subTest(shape=name, agent=agent):
                    cmd = make(2 * self.SIZE) + self.PUSH
                    self.assertEqual(self.steps(cmd, agent)[0].action, action)

    def test_unwrapping_splits_as_before(self):
        # The (prefix, command, hidden, spliced) the policy made of these words before #360.
        cases = {
            "A=1 a[x]=2 ls -l": (["A=1", "a[x]=2"], ["ls", "-l"], "", False),
            ">a 2> b <<<x cat": ([">a", "2>", "b", "<<<x"], ["cat"], "", False),
            "if ! env -u X -i A=1 B=2 git log": (
                ["if", "!", "env", "-u", "X", "-i", "A=1", "B=2"], ["git", "log"], "", False),
            "sudo -u root A=1 nice -n 5 timeout 9 ls": (
                ["sudo", "-u", "root", "A=1", "nice", "-n", "5", "timeout", "9"], ["ls"], "",
                False),
            "env -S '-i A=1' env -- B=2 ls": (
                ["env", "-i", "A=1", "env", "--", "B=2"], ["ls"], "", True),
            "env -S 'A=1 -i' env ls": (["env", "A=1"], ["-i", "env", "ls"], "", True),
            "env -S '$X' ls": ([], ["env", "-S", "$X", "ls"], "env -S", False),
            "stdbuf -o0 taskset 1 ionice -c2 ls": (
                ["stdbuf", "-o0", "taskset", "1", "ionice", "-c2"], ["ls"], "", False),
            "ionice -p 1": (["ionice", "-p", "1"], [], "", False),
            "chroot / >a": (["chroot", "/", ">a"], ["sh"], "", False),
            "chroot /": (["chroot", "/"], ["sh"], "", False),
            "nice -n": (["nice", "-n"], [], "", False),
            "timeout": (["timeout"], [], "", False),
            "command -p -- declare a=1": (["command", "-p", "--"], ["declare", "a=1"], "",
                                          False),
            "setsid $X": (["setsid"], ["$X"], "setsid", False),
        }
        for words, expected in cases.items():
            with self.subTest(words=words):
                self.assertEqual(policy._unwrap_parts(policy._shell_words(words)), expected)


class RunnerChainTest(unittest.TestCase):
    """A chain of command runners (`flock /l flock /l ... ls`) is read without recursion as
    deep as the chain, and its words are lexed once (#372). Before, each runner's command was
    written out and lexed again, about 4x the lexing per doubling of the chain, and past about
    1,000 runners Python raised RecursionError, which denied the command whatever it ran.

    The policy counts the characters it lexes in `policy._lex_steps`, and these tests bound
    the count, not the seconds."""

    AGENTS = (None, "implementer", "reviewer")
    STATUS = "g" + "it status"
    PUSH = "g" + "it push origin main"
    REMOVE = "dock" + "er rm -f x"
    # One runner of each shape, with the wrappers, assignments, and redirections that may stand
    # between runners.
    SHAPES = {
        "flock": "flock /tmp/l ",
        "flock options": "flock -w 1 /tmp/l ",
        "watch -x": "watch -x ",
        "runuser": "runuser -u x ",
        "find -exec": "find . -exec ",
        "wrappers between": "flock /tmp/l sudo -u x nice -n 1 ",
        "assignments and redirections between": "flock /tmp/l A=1 >/dev/null ",
        "env -S": "env -S 'flock /tmp/l' ",
    }
    COUNT = 200
    # The line is lexed once: the runners' commands are not lexed again.
    LEX_PER_BYTE = 2
    SLACK = 100
    # Deeper than Python's default recursion limit allows a recursive reading.
    LONG = 5000

    def lexed(self, command, agent=None):
        """Judge the command: its decision and the characters the policy lexed."""
        policy._lex_steps = 0
        decision = policy.evaluate(command, {}, agent=agent)
        return decision, policy._lex_steps

    def test_a_chain_of_runners_is_lexed_once(self):
        for name, runner in self.SHAPES.items():
            for agent in self.AGENTS:
                with self.subTest(shape=name, agent=agent):
                    small = runner * self.COUNT + self.STATUS
                    large = runner * (2 * self.COUNT) + self.STATUS
                    few, many = self.lexed(small, agent)[1], self.lexed(large, agent)[1]
                    label = f"{large[:24]!r} ({len(small)} then {len(large)} bytes)"
                    self.assertLessEqual(many, 2 * few + self.SLACK,
                                         f"{label} lexed {few} then {many}: not linear")
                    self.assertLessEqual(many, self.LEX_PER_BYTE * len(large) + self.SLACK,
                                         f"{label} lexed {many}: over "
                                         f"{self.LEX_PER_BYTE} per byte")

    def test_the_policy_counts_its_lexing(self):
        # A count that stays at zero would pass every linearity check.
        cmd = self.SHAPES["flock"] * self.COUNT + self.STATUS
        self.assertGreaterEqual(self.lexed(cmd)[1], len(cmd))

    def test_a_long_chain_is_judged_as_a_short_one(self):
        cases = [(None, self.STATUS), (None, self.PUSH), (None, self.REMOVE),
                 ("reviewer", self.STATUS)]
        for agent, command in cases:
            with self.subTest(agent=agent, command=command):
                short = policy.evaluate("flock /tmp/l " + command, {}, agent=agent)
                # The CPU time, bound to half the hook timeout as ChainCopyTest's long chains
                # are (#1475): the reviewer case took 16.8 s before the launch-start rules
                # read each command's words once (#1502).
                start = time.process_time()
                long = policy.evaluate("flock /tmp/l " * self.LONG + command, {}, agent=agent)
                seconds = time.process_time() - start
                self.assertEqual(long, short)
                self.assertLess(seconds, BraceCostTest.HOOK_TIMEOUT / 2,
                                f"flock x {self.LONG} took {seconds:.3f} s of CPU time: over "
                                f"half the hook timeout of {BraceCostTest.HOOK_TIMEOUT} s")
        self.assertEqual([policy.evaluate("flock /tmp/l " + c, {}).action
                          for c in (self.STATUS, self.PUSH, self.REMOVE)],
                         ["allow", "ask", "deny"])

    def test_chains_of_lines_take_no_deep_recursion(self):
        # eval and watch run their words as a line, and git bisect run its command: a chain
        # of them is read without recursion as deep as the chain, though each line is still
        # read again (600 levels: past the recursion limit before #372).
        for runner, count in (("eval ", 600), ("watch ", 600), ("g" + "it bisect run ", 400)):
            with self.subTest(runner=runner):
                short = policy.evaluate(runner + self.PUSH, {})
                long = policy.evaluate(runner * count + self.PUSH, {})
                self.assertEqual(long, short)
                self.assertEqual(long.action, "ask")

    def test_a_runner_command_reads_back_as_its_words(self):
        # A runner hands its command on as its words with _requoted's text (raw), not lexed
        # again: the text must lex back to the same words, with no brace it could expand.
        words = ["", "a b", "'", '"', "\\", "$x", "${a}", "$(id)", "`id`", "a\\$b", "{a,b}",
                 "{1..9}", "x{a,b}y", "~", "~/x", "a[x]=1", "A={a,b}", "*", "?", "#c", "\n",
                 "a\\\nb", "!x", "$'\\n'", 'a"$b\\', "--", "-c", ";", "&&", "|", ">x", "<<<x",
                 "2>&1", "(", ")", "\t", "é", "$", "a$", "\\$", '"$x"', "'$x'"]
        lines = [words, list(reversed(words)), ["A=1"] + words, ["flock", "/l"] + words]
        lines += [[w, "ls"] for w in words] + [["ls", w] for w in words]
        for line in lines:
            with self.subTest(words=line[:3]):
                raw = policy._requoted(line)
                self.assertEqual(policy._shell_words(raw), line)
                self.assertFalse(policy._braces_overflow(raw))


class ChainCopyTest(unittest.TestCase):
    """Each level of a chain of runners (`flock /l flock /l ... ls`) reads the words after it
    as a view of the words of the line, not a copy, and a chain of lines (`eval eval ... ls`,
    `watch watch ... ls`, `git bisect run git bisect run ... ls`) hands its words on instead of
    writing them out and reading them again (#375). Before, each level copied the rest of the
    chain (its words, segment, and raw text), about 4x the work per doubling, and 1,500 `eval`
    took about 5.9 s, past the evaluation budget.

    The policy counts the words its walks read or copy in `policy._unwrap_steps` and the
    characters it lexes in `policy._lex_steps`; these tests bound the counts, not the seconds.
    """

    AGENTS = (None, "implementer", "reviewer")
    STATUS = "g" + "it status"
    PUSH = "g" + "it push origin main"
    REMOVE = "dock" + "er rm -f x"
    STAGE = "g" + "it add src"
    # Runners whose command is a list of words (see RunnerChainTest.SHAPES), and programs that
    # run their words as a command line.
    RUNNERS = RunnerChainTest.SHAPES
    LINES = {
        "eval": "eval ",
        "eval --": "eval -- ",
        "watch": "watch ",
        "watch options": "watch -n 1 ",
        "git bisect run": "g" + "it bisect run ",
        "flock then eval": "flock /tmp/l eval ",
    }
    COUNT = 200
    # Each word is read a few times by the step that takes it, and lexed once with the line.
    STEPS_PER_BYTE = 3
    SLACK = 100
    # Past the evaluation budget before #375 (about 5.9 s for 1,500 `eval`).
    LONG = 1500

    def steps(self, command, agent=None, is_directory=None):
        """Judge the command: its decision and the words and characters the policy read."""
        policy._unwrap_steps = policy._lex_steps = 0
        decision = policy.evaluate(command, {}, agent=agent, is_directory=is_directory)
        return decision, policy._unwrap_steps + policy._lex_steps

    def assert_linear(self, shapes, count):
        for name, runner in shapes.items():
            for agent in self.AGENTS:
                with self.subTest(shape=name, agent=agent):
                    small = runner * count + self.STATUS
                    large = runner * (2 * count) + self.STATUS
                    # The CPU time of both judgements, bound to half the hook timeout as the
                    # long chains are (#1475): the slowest pair takes about 0.27 s of CPU, so
                    # host load alone does not fail it (#1457), while work that would time the
                    # hook out still does.
                    start = time.process_time()
                    few, many = self.steps(small, agent)[1], self.steps(large, agent)[1]
                    seconds = time.process_time() - start
                    label = f"{large[:24]!r} ({len(small)} then {len(large)} bytes)"
                    self.assertLessEqual(many, 2 * few + self.SLACK,
                                         f"{label} took {few} then {many} steps: not linear")
                    self.assertLessEqual(many, self.STEPS_PER_BYTE * len(large) + self.SLACK,
                                         f"{label} took {many} steps: over "
                                         f"{self.STEPS_PER_BYTE} per byte")
                    self.assertLess(seconds, BraceCostTest.HOOK_TIMEOUT / 2,
                                    f"{label} took {seconds:.3f} s of CPU time: over half the "
                                    f"hook timeout of {BraceCostTest.HOOK_TIMEOUT} s")

    def test_a_chain_of_runners_copies_no_words(self):
        self.assert_linear(self.RUNNERS, self.COUNT)

    def test_a_chain_of_lines_is_read_once(self):
        self.assert_linear(self.LINES, self.COUNT // 2)

    # The tests that time their judgements through assert_linear.
    LINEAR = ("test_a_chain_of_runners_copies_no_words", "test_a_chain_of_lines_is_read_once")

    def test_host_load_alone_does_not_fail_the_linearity_checks(self):
        # A loaded host stretches the wall clock, not the CPU time the policy takes (#1457).
        for clock in ("time.monotonic", "time.perf_counter"):
            with self.subTest(clock=clock):
                self.assertEqual(BraceCostTest.run_with_clock(ChainCopyTest, self.LINEAR,
                                                              clock, COUNT=8), [])

    def test_a_slow_judgement_still_fails_the_linearity_checks(self):
        for name in self.LINEAR:
            with self.subTest(test=name):
                self.assertNotEqual(BraceCostTest.run_with_clock(
                    ChainCopyTest, (name,), "time.process_time", COUNT=8), [])

    def test_the_staging_check_reads_no_chain(self):
        # The hook always passes is_directory, so every line takes the staging check: a
        # segment that is not a `git add` is not split again.
        split, read = policy.shlex.split, []

        def counted(text, *args, **kwargs):
            read.append(len(text))
            return split(text, *args, **kwargs)

        for name, runner in self.RUNNERS.items():
            with self.subTest(shape=name), mock.patch.object(policy.shlex, "split", counted):
                read.clear()
                self.steps(runner * self.COUNT + self.STATUS, is_directory=lambda path: False)
                few = sum(read)
                read.clear()
                self.steps(runner * (2 * self.COUNT) + self.STATUS,
                           is_directory=lambda path: False)
                self.assertLessEqual(sum(read), 2 * few + self.SLACK,
                                     f"split {few} then {sum(read)} characters: not linear")

    def test_a_long_chain_is_judged_as_a_short_one(self):
        for name, runner in self.LINES.items():
            for agent, command in [(None, self.PUSH), (None, self.REMOVE),
                                   ("reviewer", self.STATUS)]:
                with self.subTest(shape=name, agent=agent, command=command):
                    short = policy.evaluate(runner + command, {}, agent=agent)
                    # The bound is the PreToolUse hook's timeout (BraceCostTest.HOOK_TIMEOUT,
                    # 10 s in .claude/settings.json): a judgement past it times the hook out.
                    # It reads this process's CPU time, not the wall clock, which a loaded
                    # host stretched to 12.4 s once (#1407): host load alone does not fail
                    # it, while an evaluation that does 10 s of work still does. Half the
                    # timeout leaves a margin under load (#1475): the `git bisect run`
                    # reviewer case took 10.05 s and 13.43 s of CPU on a loaded host once.
                    start = time.process_time()
                    long = policy.evaluate(runner * self.LONG + command, {}, agent=agent)
                    seconds = time.process_time() - start
                    self.assertEqual(long, short)
                    self.assertLess(seconds, BraceCostTest.HOOK_TIMEOUT / 2,
                                    f"{name} x {self.LONG} took {seconds:.3f} s of CPU time: "
                                    f"over half the hook timeout of "
                                    f"{BraceCostTest.HOOK_TIMEOUT} s")

    @staticmethod
    def run_the_long_chain_check(clock):
        """Run test_a_long_chain_is_judged_as_a_short_one on short chains, with `clock`
        reading 12.4 s more on each call: as slow as a loaded host once made it (#1407)."""
        readings = []

        def slow():
            readings.append(None)
            return 12.4 * len(readings)

        result = unittest.TestResult()
        with mock.patch.object(ChainCopyTest, "LONG", 2), mock.patch(clock, slow):
            ChainCopyTest("test_a_long_chain_is_judged_as_a_short_one").run(result)
        return result.failures + result.errors

    def test_host_load_alone_does_not_fail_the_long_chain_check(self):
        # A loaded host stretches the wall clock, not the CPU time the policy takes (#1407).
        self.assertEqual(self.run_the_long_chain_check("time.monotonic"), [])
        self.assertEqual(self.run_the_long_chain_check("time.perf_counter"), [])

    def test_a_slow_judgement_still_fails_the_long_chain_check(self):
        self.assertNotEqual(self.run_the_long_chain_check("time.process_time"), [])

    def test_a_staged_directory_at_the_end_of_a_chain_is_denied(self):
        for name, runner in dict(self.RUNNERS, **self.LINES).items():
            with self.subTest(shape=name):
                decision = policy.evaluate(runner * self.COUNT + self.STAGE, {},
                                           is_directory=lambda path: path == "src")
                self.assertEqual(decision, policy.Decision(
                    "deny", policy.DIRECTORY_STAGING_REASON))


class LaunchChainReadTest(unittest.TestCase):
    """The launch-start rules (_launch_git_dir_writes, _launch_start_kind,
    _agent_destination_shell_write) read each command's words once, or skip a command
    cheaply when it cannot run a script or write (#1502). Each command of a chain of runners
    (`flock /l flock /l ... ls`) holds the rest of the chain, and reading all of its words
    for each command cost the square of the chain's length: 16.8 s of CPU for 5000 `flock`
    judged for a reviewer. The cheap paths: a program that runs no script file is not read
    for one (_launch_script_program), only an interpreter's words are read for its writes
    (_write_interpreter), only a `cd` or `pushd` for the directories it enters, and the line's
    text is joined for its searches only when one of its texts holds what every match needs
    (_launch_searched_text). Every command they cannot skip takes the full reading.

    The tests count the words read from the views of the line's words (policy._Words), not
    the seconds."""

    AGENTS = (None, "implementer", "reviewer")
    STATUS = "g" + "it status"
    RUNNER = "flock /tmp/l "
    COUNT = 200
    SLACK = 100
    # Words read per word of the line, every rule included: about 4 on the branch head.
    READS_PER_WORD = 8
    LAUNCHER = "python3 scripts/" + policy._LAUNCHER + " start"
    KELVIN = "K"  # folds to `k`, as the rules ignore case
    # Commands the cheap paths cannot skip: each runs a script, writes, enters a directory,
    # or names the git directory, the hooks, or the launcher.
    ENDS = (
        "python3 .git/hooks/x.py", "python3 x.py .git/config",
        "python3 -c 'open(\".git/config\", \"w\")'", "/usr/bin/python3.12 .git/x.py",
        "sh .git/hooks/pre-commit", "bash -c 'echo x > .git/config'", "source .git/x",
        ". .git/x", "perl -e 'open(F, \">.git/config\")'", "perl5 -pi -e s/a/b/ .git/config",
        "node -e 'require(\"fs\").writeFileSync(\".git/config\", \"\")'",
        "ruby -e 'File.write(\".git/config\", \"\")'",
        "cp x .git/hooks/pre-commit", "tee .git/config", "cat x > .git/HOOKS/pre-commit",
        "cp x .git/hoo" + KELVIN + "s/pre-commit", "chmod +x .git/hooks/pre-commit",
        "g" + "it config core.hooksPath /tmp/h", "g" + "it -c core.HooksPath=/tmp/h status",
        "cd .git && python3 x.py", "pushd .git && sh x", "env -C .git python3 x.py",
        "GIT_DIR=/tmp/r sh x", "shopt -s dotglob; cp x .g*/config",
        LAUNCHER, "sh -c '" + LAUNCHER + "'", "cp scripts/" + policy._LAUNCHER + " /tmp/x",
        "python3 - <<'EOF'\nopen('.git/config', 'w')\nEOF",
        "echo x > .claude/settings.json", "python3 -c 'open(\".claude/settings.json\", \"w\")'",
    )

    def reads(self, command, agent):
        """Judge the command: the words read from the views of the line's words."""
        read, iterate = [0], policy._Words.__iter__

        def counted(words):
            for word in iterate(words):
                read[0] += 1
                yield word

        with mock.patch.object(policy._Words, "__iter__", counted):
            policy.evaluate(command, {}, agent=agent)
        return read[0]

    def test_a_chain_reads_each_word_a_bounded_number_of_times(self):
        for name, runner in RunnerChainTest.SHAPES.items():
            for agent in self.AGENTS:
                with self.subTest(shape=name, agent=agent):
                    small = runner * self.COUNT + self.STATUS
                    large = runner * (2 * self.COUNT) + self.STATUS
                    few, many = self.reads(small, agent), self.reads(large, agent)
                    self.assertLessEqual(many, 2 * few + self.SLACK,
                                         f"read {few} then {many} words: not linear")
                    words = len(large.split())
                    self.assertLessEqual(many, self.READS_PER_WORD * words + self.SLACK,
                                         f"read {many} words for {words}")

    def test_a_program_that_runs_no_script_is_not_read_for_one(self):
        def full(words):
            argv, at, _ = policy._launch_argv(words)
            k = policy._launch_argv_script(argv)
            return None if k is None else at[k]

        skipped = (["flock", "/l", "python3", "x"], ["g" + "it", "status"], ["ls", "-la"],
                   ["/usr/bin/env", "sh", "x"], ["perl", "x.pl"], ["sudo", "bash", "x"])
        read = (["python3", "x.py"], ["/usr/bin/python3.12", "x"], ["bash", "x"],
                ["sh", "<", "x"], ["sh", "2>/dev/null", "x"], ["zsh", "-c", "x"],
                ["source", "x"], ["", "x"], [], ["python3", "-m", "x"], ["python3"])
        for words in skipped + read:
            with self.subTest(words=words), mock.patch.object(
                    policy, "_launch_argv", wraps=policy._launch_argv) as argv:
                found = policy._launch_script_run(words)
                self.assertEqual(argv.call_count, 0 if words in skipped else 1)
                self.assertEqual(found, full(words))
        self.assertEqual(policy._launch_script_run(["python3", "<", "y", "x.py"]), 3)
        self.assertEqual(policy._launch_script_run(["source", "x"]), 1)

    def test_only_an_interpreter_is_read_for_its_writes(self):
        for name in ("python3", "python3.12", "python", "perl", "perl5", "node", "nodejs",
                     "ruby"):
            with self.subTest(name=name):
                self.assertTrue(policy._write_interpreter(name))
        for name in ("flock", "g" + "it", "ls", "sh", "env", "", "rubyx", "nod"):
            with self.subTest(name=name):
                self.assertFalse(policy._write_interpreter(name))

    def test_the_searched_text_is_joined_only_when_a_search_may_match(self):
        chain = self.RUNNER * 3 + self.STATUS
        self.assertEqual(policy._launch_searched_text(chain, policy._line_commands(chain)), "")
        for end in ("cat .git/config", "cat .GIT/config", "ls hoo" + self.KELVIN + "s",
                    "ls hookſ", "ls --git-dir", "ls GIT_DIR", self.LAUNCHER,
                    "shopt -s dotglob", "GLOBIGNORE=x ls"):
            line = self.RUNNER * 3 + end
            commands = policy._line_commands(line)
            with self.subTest(end=end):
                joined = "\n".join([line] + [policy._launch_text(c.words) for c in commands])
                self.assertEqual(policy._launch_searched_text(line, commands), joined)
        # A word only a view's head holds, and one only the line holds.
        head = policy._Words(("cat", ".git/config"), policy._Base(["ls", "a"]), 0, 2)
        commands = [types.SimpleNamespace(words=head)]
        self.assertNotEqual(policy._launch_searched_text("ls a", commands), "")
        commands = [types.SimpleNamespace(words=["ls", "a"])]
        self.assertNotEqual(policy._launch_searched_text("cat .git/x", commands), "")

    def test_every_match_of_a_searched_pattern_holds_a_searched_word(self):
        # What _launch_searched_text looks for is in every match of the patterns it serves,
        # case folds included, so a text without it matches none of them.
        samples = {
            policy._LAUNCH_GIT_DIR_MENTION: (".git", ".GIT", "--git-dir", "--absolute-git-dir",
                                             "--git-common-dir", "--git-path", "GIT_DIR",
                                             "git_common_dir", "hooks", "HOO" + self.KELVIN
                                             + "S", "hookſ"),
            policy._LAUNCH_NAME: (policy._LAUNCHER, "AGENT_LAUNCH", "agent_launch"),
            policy._LAUNCH_HOOKS_PATH: (".git/hooks", ".git//./HOOKS", "--git-path\nhooks",
                                        "--git-path='hooks", "GIT_DIR=/r/hooks",
                                        "--git-common-dir /r/hoo" + self.KELVIN + "s"),
            policy._LAUNCH_HOOKS_KEY: ("core.hooksPath", "HOOKSPATH", "hookſpath"),
        }
        for pattern, texts in samples.items():
            for text in texts:
                with self.subTest(pattern=pattern.pattern[:24], text=text):
                    self.assertIsNotNone(pattern.search(text))
                    self.assertIsNotNone(policy._LAUNCH_SEARCHED.search(text))

    def test_every_judgement_stays_without_the_cheap_paths(self):
        lines = [self.STATUS] + list(self.ENDS)
        lines += [self.RUNNER * 3 + end for end in lines]
        for agent in self.AGENTS:
            for line in lines:
                with self.subTest(line=line, agent=agent):
                    cheap = policy.evaluate(line, {}, agent=agent)
                    with mock.patch.object(policy, "_launch_script_program",
                                           return_value=True), \
                            mock.patch.object(policy, "_write_interpreter",
                                              return_value=True), \
                            mock.patch.object(policy, "_LAUNCH_SEARCHED", re.compile("")):
                        full = policy.evaluate(line, {}, agent=agent)
                    self.assertEqual(cheap, full)

    def test_a_chain_that_writes_or_starts_is_still_denied(self):
        for end in ("cp x .git/hooks/pre-commit", "python3 -c 'open(\".git/config\", \"w\")'",
                    "sh .git/hooks/pre-commit", self.LAUNCHER, "echo x > .claude/settings.json"):
            line = self.RUNNER * self.COUNT + end
            with self.subTest(end=end):
                self.assertEqual(policy.evaluate(line, {}, agent="implementer").action, "deny")


class ShellCommentTest(unittest.TestCase):
    """An unquoted `#` that begins a word starts a comment that ends at the newline, as in
    bash: a quote inside a comment opens nothing, and the next line is a new command."""

    AGENTS = (None, "implementer", "reviewer")
    FILES = {"/tmp/v.md": MAINTAINER_LINES + "\n"}

    def evaluate(self, command, agent):
        return policy.evaluate(command, {}, agent=agent, read_file=self.FILES.get)

    def test_a_quote_in_a_comment_hides_no_line(self):
        for line, expected in {"gh pr comment 1 --body-file /tmp/v.md": "deny",
                               "git push origin main": "ask", "git merge x": "deny",
                               "docker rm -f x": "deny"}.items():
            for opener in ("echo hi #'", 'echo hi #"', "echo hi;#'", "#'", "echo hi >/dev/null #'"):
                cmd = opener + "\n" + line + " #'"
                with self.subTest(cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, None).action, expected)
        cmd = "echo hi #'\ngh pr comment 1 --body-file /tmp/v.md #'"
        for agent in self.AGENTS:
            with self.subTest(agent=agent):
                self.assertEqual(self.evaluate(cmd, agent).action, "deny")

    def test_the_rest_of_the_line_is_ignored(self):
        # Each expected list is what bash 5 prints for the same words.
        for cmd, words in {
            "echo hi # gh pr merge 1": [("echo", "hi")],
            "echo a#b \"#\" '#' \\# ${#x} $# x # c d": [
                ("echo", "a#b", "#", "#", "#", "${#x}", "$#", "x")],
            "echo a \\\n#b\necho next": [("echo", "a"), ("echo", "next")],
            "echo {a,#b} x{#,y}": [("echo", "a", "#b", "x#", "xy")],
            "echo $(echo q)#y": [("echo", "#y"), ("echo", "q")],
        }.items():
            with self.subTest(cmd=cmd):
                self.assertEqual([c.words for c in policy._commands(cmd)], words)
        self.assertEqual(policy._shell_words("echo hi # a 'b"), ["echo", "hi"])
        self.assertEqual(policy._shell_words("echo a#b #c\nd"), ["echo", "a#b", "d"])
        self.assertEqual(self.evaluate("gh pr comment 1 --body ok # '", None).action, "allow")



class HeredocLinesTest(unittest.TestCase):
    """Several heredocs on separate lines of one command are each read in turn."""

    AGENTS = (None, "implementer", "reviewer")

    def evaluate(self, command, agent):
        return policy.evaluate(command, {}, agent=agent, read_file=lambda path: "Thanks.\n")

    def test_two_and_three_heredocs_on_separate_lines(self):
        two = "cat > /tmp/a.md <<'EOF'\nx\nEOF\ncat > /tmp/b.md <<'EOF'\ny\nEOF"
        for cmd in [two, two + "\ncat > /tmp/c.md <<'EOF'\nz\nEOF",
                    "cat <<A\nx\nA\necho hi\ncat <<B\ny\nB",
                    "cat <<A\nx\nA\ncat <<B\ny\nB\ncat <<C\nz\nC"]:
            for agent in self.AGENTS:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent).action, "allow")

    def test_a_later_heredoc_fed_to_a_shell_is_still_run(self):
        for cmd in ["cat <<A\nx\nA\nbash <<B\ngit merge x\nB",
                    "bash <<A\necho hi\nA\ncat <<B\ny\nB\nbash <<C\ngit merge x\nC"]:
            for agent in self.AGENTS:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent).action, "deny")


class AnsiCQuotingTest(unittest.TestCase):
    """`$'...'` is read as bash reads it (bash manual, ANSI-C Quoting): a backslash escapes
    the next character, so `\'` does not end it, and the decoded text is the word."""

    AGENTS = (None, "implementer", "reviewer")
    FILES = {"/tmp/v.md": MAINTAINER_LINES + "\n"}

    def evaluate(self, command, agent):
        return policy.evaluate(command, {}, agent=agent, read_file=self.FILES.get)

    def test_an_escaped_quote_hides_no_line(self):
        lines = {"gh pr comment 1 --body-file /tmp/v.md": ("deny", "deny", "deny"),
                 "git push origin main": ("ask", "ask", "deny"),
                 "git merge x": ("deny", "deny", "deny"),
                 "docker rm -f x": ("deny", "deny", "deny")}
        for line, expected in lines.items():
            for opener in ("echo $'a\\''", "echo $'a\\'b'", "echo $'\\\\\\''"):
                for cmd in (opener + "\n" + line + " #'", opener + "; " + line):
                    for agent, action in zip(self.AGENTS, expected):
                        with self.subTest(agent=agent, cmd=cmd):
                            self.assertEqual(self.evaluate(cmd, agent).action, action)
        for cmd in ["echo $(echo $'a\\'')\ngit merge x", "echo `echo $'a\\''`; git merge x"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd, None).action, "deny")

    def test_the_escapes_are_decoded(self):
        # Each expected word is what bash 5 prints for the same word.
        for word, text in {
            "$'a\\nb'": "a\nb", "$'\\t\\\\\\'\\\"'": "\t\\'\"", "$'\\x41\\x414'": "AA4",
            "$'\\101\\1010'": "AA0", "$'\\u0041\\U00000042'": "AB",
            "$'\\cA\\c?\\cz'": "\x01\x7f\x1a", "$'\\c\\\\'": "\x1c",
            "$'\\e\\E\\a\\b\\f\\r\\v\\?'": "\x1b\x1b\x07\x08\x0c\r\x0b?",
            "$'\\q\\x\\xZ\\u\\c'": "\\q\\x\\xZ\\u\\c", "$'\\x{41}'": "A", "$'a\\0b'c": "ac",
            "x$'p'\"q\"'r'": "xpqr", "$'{a,b}'": "{a,b}", "$'#'": "#",
        }.items():
            with self.subTest(word=word):
                self.assertEqual(policy._shell_words("echo " + word), ["echo", text])
        self.assertEqual(policy._shell_words("git $'pu\\x73h' origin main"),
                         ["git", "push", "origin", "main"])
        self.assertIsNone(policy._lex("echo $'a\\'"))

    def test_a_decoded_body_is_read_as_posted(self):
        verdict = "$'x\\n" + MAINTAINER_LINES.replace("\n", "\\n") + "'"
        for agent in self.AGENTS:
            with self.subTest(agent=agent):
                decision = self.evaluate("gh pr comment 1 --body " + verdict, agent)
                self.assertEqual(decision.action, "deny")
                self.assertIn("MAINTAINER-VERDICT line no longer counts", decision.reason)
        review = "$'x\\n" + REVIEW_LINES.replace("\n", "\\n") + "'"
        self.assertEqual(self.evaluate("gh pr comment 1 --body " + review, "implementer").action,
                         "deny")
        self.assertEqual(self.evaluate("gh pr comment 1 --body $'Thanks.\\nBye.'", None).action,
                         "allow")
        self.assertEqual(policy._posts("gh pr comment 1 --body $'a\\nb'", None), (["a\nb"], None))

    def test_a_special_parameter_starts_no_quote(self):
        # bash reads `$$` (and `$?`, `$!`, ...) first, so `$$'\'` is the PID and then a closed
        # single-quoted `\`: the next command runs (bash manual, Special Parameters).
        lines = {"gh pr comment 1 --body-file /tmp/v.md": ("deny", "deny", "deny"),
                 "git push origin main": ("ask", "ask", "deny"),
                 "git merge x": ("deny", "deny", "deny"),
                 "docker rm -f x": ("deny", "deny", "deny")}
        for line, expected in lines.items():
            cmds = []
            for special in ("$$", "$?", "$!", "$#", "$-", "$@", "$*", "$0", "$9"):
                opener = "echo " + special + "'\\'"
                cmds += [opener + " ; " + line + " #'", opener + "\n" + line + " #'"]
            cmds += ["echo $(echo $$'\\' ) ; " + line + " #')",
                     "echo $(echo $$'\\' )\n" + line + " #')",
                     "echo \"$(echo $$'\\')\" ; " + line + " #'"]
            for cmd in cmds:
                for agent, action in zip(self.AGENTS, expected):
                    with self.subTest(agent=agent, cmd=cmd):
                        self.assertEqual(self.evaluate(cmd, agent).action, action)
        for cmd in ("echo $$", "echo \"$$\"", "echo $'a'$$", "echo $$$'b'"):
            for agent in self.AGENTS:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent).action, "allow")
        self.assertEqual(policy._shell_words("echo $$'\\' $$$'b' $'a'$$"),
                         ["echo", "$$\\", "$$b", "a$$"])

    def test_a_carriage_return_breaks_a_line(self):
        # GitHub may render a lone `\r` as a line break, so a verdict after one counts.
        files = {"/tmp/cr.md": "x\r" + MAINTAINER_LINES + "\n",
                 "/tmp/review.md": "x\r" + REVIEW_LINES.replace("\n", "\r")}
        bodies = ["--body-file /tmp/cr.md",
                  "--body $'x\\r" + MAINTAINER_LINES.replace("\n", "\\r") + "'",
                  "--body $'x\\cM" + MAINTAINER_LINES.replace("\n", "\\cM") + "'"]
        for body in bodies:
            for agent in self.AGENTS:
                with self.subTest(agent=agent, body=body):
                    decision = policy.evaluate("gh pr comment 1 " + body, {}, agent=agent,
                                               read_file=files.get)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("MAINTAINER-VERDICT line no longer counts", decision.reason)
        review = "gh pr comment 1 --body-file /tmp/review.md"
        self.assertEqual(policy.evaluate(review, {}, agent="implementer",
                                         read_file=files.get).action, "deny")
        self.assertEqual(policy.verdict_records(review, files.get),
                         [("APPROVE", "abc1234def56")])

class WrappedCommandTest(unittest.TestCase):
    """A command run by a wrapper, a trap, or a shell fed text written before the command word
    is judged like the bare command, for every caller (#162)."""

    AGENTS = (None, "implementer")
    PUSH = "g" + "it push origin main"
    REMOVE = "docker rm -f x"
    # Each wrapper, with CMD where the command goes.
    WRAPPERS = [
        "find . -exec CMD \\;",
        "find . -name x -execdir CMD {} +",
        "find . -ok CMD \\;",
        "find . -okdir CMD \\;",
        "find . -type f -exec true \\; -exec CMD \\;",
        "stdbuf -o0 CMD",
        "stdbuf -o 0 -e L CMD",
        "stdbuf --output L CMD",
        "setsid -f CMD",
        "setsid --wait CMD",
        "flock /tmp/l CMD",
        "flock -w 5 -n /tmp/l CMD",
        "flock /tmp/l -c 'CMD'",
        "flock -E 3 /tmp/l --command 'CMD'",
        "watch CMD",
        "watch -n 5 -d CMD",
        "watch -x CMD",
        "watch 'CMD'",
        "parallel CMD ::: 1 2",
        "parallel -j 2 CMD ::: a",
        "parallel ::: 'CMD'",
        "parallel sh -c {} ::: 'CMD'",
        "parallel sh -c ::: 'CMD'",
        "parallel bash -c {} ::: 'CMD'",
        "parallel 'sh -c {}' ::: 'CMD'",
        "parallel -q sh -c {} ::: 'CMD'",
        "parallel --quote bash -c {} ::: 'CMD'",
        "parallel -j 2 sh -c {} ::: x 'CMD'",
        "script -c 'CMD'",
        "script -q -c 'CMD' /dev/null",
        "script --command='CMD'",
        "script -qc 'CMD'",
        "su -c 'CMD'",
        "su - root -c 'CMD'",
        "su --command 'CMD' root",
        "su root -- -c 'CMD'",
        "runuser -u bob CMD",
        "runuser -u bob -- CMD",
        "runuser bob -c 'CMD'",
        "chroot / CMD",
        "chroot --userspec bob:bob / CMD",
        "unshare -r CMD",
        "unshare --setuid 0 -f CMD",
        "unshare --mount=/tmp/ns CMD",
        "nsenter -t 1 -m CMD",
        "nsenter --target 1 -S 0 CMD",
        "ionice -c 3 CMD",
        "ionice -c3 -n7 CMD",
        "chrt -f 10 CMD",
        "chrt --other 0 CMD",
        "taskset 0x1 CMD",
        "taskset -c 0,1 CMD",
        "numactl -N 0 CMD",
        "numactl --interleave=all CMD",
        "numactl -C 0 -m 0 CMD",
        "systemd-run --user CMD",
        "systemd-run -p Nice=5 --unit x -t CMD",
        "busybox CMD",
        "env -S 'CMD'",
        "env -S'CMD'",
        "env --split-string='CMD'",
        "env --split-string 'CMD'",
        "env -iS 'CMD'",
        "env -S '-i X=1 CMD'",
        "sudo stdbuf -o0 CMD",
        "nice find . -exec CMD \\;",
        "timeout 5 setsid CMD",
        "stdbuf -o0 sh -c 'CMD'",
        "trap 'CMD' EXIT",
        "trap -- 'CMD' EXIT INT",
    ]

    def evaluate(self, command, agent):
        return policy.evaluate(command, {}, agent=agent)

    def test_a_wrapped_push_asks_and_a_wrapped_removal_is_denied(self):
        for agent in self.AGENTS:
            self.assertEqual(self.evaluate(self.PUSH, agent).action, "ask")
            self.assertEqual(self.evaluate(self.REMOVE, agent).action, "deny")
        for form in self.WRAPPERS:
            # find fills in `{}` at run time, which could name a bot's branch (#597).
            push = "deny" if form.startswith("find") and "{}" in form else "ask"
            for agent in self.AGENTS:
                with self.subTest(form=form, agent=agent):
                    self.assertEqual(
                        self.evaluate(form.replace("CMD", self.PUSH), agent).action, push)
                    self.assertEqual(
                        self.evaluate(form.replace("CMD", self.REMOVE), agent).action, "deny")
            with self.subTest(form=form, agent="reviewer"):
                for cmd in (self.PUSH, self.REMOVE):
                    self.assertEqual(
                        self.evaluate(form.replace("CMD", cmd), "reviewer").action, "deny")

    def test_a_wrapped_command_word_the_policy_cannot_read_is_denied(self):
        for cmd in ["find . -exec {} \\;", "find . -exec $X push \\;", "stdbuf -o0 $X push",
                    "setsid $(echo g" + "it) push origin main", "chroot / \"$X\"",
                    "env -S '${X} push'", "parallel", "parallel -j 2",
                    "echo x | parallel -j 2", "parallel :::: cmds.txt",
                    "parallel sh -c {} :::: cmds.txt", "echo x | parallel sh -c {}",
                    "parallel -a cmds.txt bash -c", "parallel sh -c {.} ::: x.y",
                    "parallel -I XX sh -c XX ::: x", "parallel --plus bash -c {} ::: x"]:
            for agent in self.AGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    decision = self.evaluate(cmd, agent)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("template ADR 0013", decision.reason)

    def test_wrappers_without_a_command_stay_allowed(self):
        for cmd in ["find . -name '*.py' -print", "find . -exec grep -l x {} +",
                    "stdbuf -o0 grep x y", "flock /tmp/l true", "watch -n 5 date",
                    "trap - EXIT", "trap -p", "trap EXIT", "trap '' INT",
                    "taskset -p 1234", "ionice -p 1234", "chrt -p 1234", "chrt -m",
                    "busybox --list", "env -S 'echo hi'", "script -q /tmp/log",
                    "parallel echo ::: a b", "parallel echo {} ::: a b",
                    "parallel gzip {.} ::: a.txt", "su -", "chroot /srv/root"]:
            for agent in self.AGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.evaluate(cmd, agent).action, "allow")

    def test_parallel_beyond_one_value_per_job_asks(self):
        # Only a literal template with one `:::` source and no option that groups values,
        # combines or pairs sources, or reads commands from input is judged value by value;
        # every other parallel run is a command built at run time (#162).
        git = "g" + "it"
        forms = [
            f"parallel -n3 {git} ::: a b c push origin main",
            f"parallel -N3 {git} ::: a b c push origin main",
            f"parallel -n 3 {git} ::: a b c push origin main",
            f"parallel --max-args=3 {git} ::: a b c push origin main",
            f"parallel -X -n3 {git} {{}} ::: a b c push origin main",
            f"parallel -n3 {git} {{}} ::: a b c push origin main",
            f"parallel -m {git} ::: push origin main",
            f"parallel -L 3 {git} ::: push origin main",
            f"parallel --xargs {git} ::: push origin main",
            f"parallel -s 100 {git} ::: push origin main",
            f"parallel {git} {{}} ::: x push ::: origin ::: main",
            f"parallel eval ::: {git} ::: x 'push origin main'",
            f"parallel --link eval ::: x {git} ::: y 'push origin main'",
            f"parallel --xapply eval ::: x {git} ::: y 'push origin main'",
            f"parallel eval ::: x {git} :::+ y 'push origin main'",
            f"parallel {{.}} push origin main ::: {git}.x",
            "parallel -a list echo",
            "parallel echo :::: list",
            "echo x | parallel echo",
            "parallel --unknown-option echo ::: a",
        ]
        for cmd in forms:
            for agent in self.AGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    # A subagent's git subcommand must be a literal word: one parallel fills
                    # in (`git {}`) is denied (#942, review of PR #986).
                    expected = "deny" if agent and f"{git} {{}}" in cmd else "ask"
                    self.assertEqual(self.evaluate(cmd, agent).action, expected)
            with self.subTest(cmd=cmd, agent="reviewer"):
                self.assertEqual(self.evaluate(cmd, "reviewer").action, "deny")
        for cmd in ["parallel echo {} ::: a b", "parallel gzip {.} ::: a.txt",
                    "parallel -j 2 -k echo {} ::: a b", "parallel echo ::: a b"]:
            for agent in self.AGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.evaluate(cmd, agent).action, "allow")

    def test_every_assignment_word_before_the_command_is_skipped(self):
        # bash's assignment words (Shell Parameters, Arrays): NAME=, NAME+=, NAME[sub]=, and
        # NAME[sub]+=; a subscript may hold blanks and control characters. env treats every
        # word with a `=` as an assignment (coreutils env.c).
        prefixes = ["FOO+=1", "A[0]=1", "A[x y]=1", "A[0]+=1", "A[x;y]=1", "A[a[1]]=1",
                    "A[x|y]=1 B+=2", "if A[x y]=1", "env FOO+=1", "env A[0]=1",
                    "env a.b=1", "FOO+=1 env A[x]=1"]
        for prefix in prefixes:
            for agent in self.AGENTS:
                with self.subTest(prefix=prefix, agent=agent):
                    self.assertEqual(self.evaluate(f"{prefix} {self.PUSH}", agent).action,
                                     "ask")
                    self.assertEqual(self.evaluate(f"{prefix} {self.REMOVE}", agent).action,
                                     "deny")
            with self.subTest(prefix=prefix, agent="reviewer"):
                self.assertEqual(self.evaluate(f"{prefix} {self.PUSH}", "reviewer").action,
                                 "deny")
        # Not in assignment position: the subscript does not join the words.
        for line in [f"echo A[x; {self.PUSH}; y]=1", f">f A[x; {self.PUSH}; y]=1"]:
            for agent in self.AGENTS:
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(self.evaluate(line, agent).action, "ask")
        for cmd in ["FOO+=1", "A[0]=1"]:
            for agent in self.AGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.evaluate(cmd, agent).action, "allow")
            with self.subTest(cmd=cmd, agent="reviewer"):
                self.assertEqual(self.evaluate(cmd, "reviewer").action, "deny")
        self.assertEqual(policy._shell_words("A[x y]=1 B[1]+=2 c d"),
                         ["A[x y]=1", "B[1]+=2", "c", "d"])
        self.assertEqual(policy._shell_words("echo A[x y]=1"), ["echo", "A[x", "y]=1"])
        self.assertEqual(policy._split("A[x;y]=1 c; d")[0], ["A[x;y]=1 c", "d"])
        for word, assigns in {"A=1": True, "A+=1": True, "A[0]=1": True, "A[x]+=1": True,
                              "A[a[1]]=1": True, "_a9[]=1": True, "9A=1": False,
                              "A[0=1": False, "A+1=2": False, "A]=1": False, "-A=1": False,
                              "A[0]]=1": False, "A": False}.items():
            with self.subTest(word=word):
                self.assertEqual(policy._assignment_word(word), assigns)

    def test_parallel_with_its_environment_set_asks(self):
        # GNU parallel reads options from PARALLEL (and its config from PARALLEL_HOME), so a
        # line that sets either builds the parallel run at run time (template ADR 0016).
        git = "g" + "it"
        forms = [
            f"PARALLEL=-n3 parallel {git} ::: a b c push origin main",
            f"env PARALLEL=-n3 parallel {git} ::: a b c push origin main",
            f"export PARALLEL=-n3; parallel {git} ::: a b c push origin main",
            f"declare -x PARALLEL=-n3; parallel {git} ::: a b c push origin main",
            f"typeset -x PARALLEL=-n3; parallel {git} ::: a b c push origin main",
            f"PARALLEL=-n3; parallel {git} ::: a b c push origin main",
            f"PARALLEL+=-n3 parallel {git} ::: a b c push origin main",
            f"PARALLEL[0]=-n3 parallel {git} ::: a b c push origin main",
            f"PARALLEL+=-n3; parallel {git} ::: a b c push origin main",
            f"env PARALLEL+=-n3 parallel {git} ::: a b c push origin main",
            "PARALLEL_HOME=/tmp/x parallel echo {} ::: a",
        ]
        for cmd in forms:
            for agent in (None, "implementer"):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.evaluate(cmd, agent).action, "ask")
            with self.subTest(cmd=cmd, agent="reviewer"):
                self.assertEqual(self.evaluate(cmd, "reviewer").action, "deny")
        for agent in self.AGENTS:
            with self.subTest(cmd="plain parallel", agent=agent):
                self.assertEqual(self.evaluate("parallel echo {} ::: a b", agent).action,
                                 "allow")
        for cmd in ["PARALLEL=-n3", "export PARALLEL=-n3", "env PARALLEL=-n3 true"]:
            for agent in (None, "implementer"):
                with self.subTest(cmd=cmd, agent=agent):
                    other = cmd.replace("PARALLEL", "OTHERVAR")
                    self.assertEqual(self.evaluate(cmd, agent).action,
                                     self.evaluate(other, agent).action)

    def test_heredoc_and_here_string_before_the_command_word(self):
        cases = {
            "<<A sh\nCMD\nA": True,
            "<<A bash <<B\nx\nA\nCMD\nB": True,
            "env <<A bash <<B\nx\nA\nCMD\nB": True,
            "<<<'CMD' bash": True,
            "<<< 'CMD' bash": True,
            "env <<<'CMD' bash": True,
            "<<A CMD\nx\nA": True,
            ">out CMD": True,
            "2>/dev/null CMD": True,
            "su <<A\nCMD\nA": True,
            "chroot / <<A\nCMD\nA": True,
            "flock /tmp/l bash <<A\nCMD\nA": True,
            "> out CMD": True,
            "2>&1 CMD": True,
            ">/tmp/x 2>&1 CMD": True,
            ">&2 CMD": True,
            "<&- CMD": True,
            ">|/tmp/x CMD": True,
            "&>/dev/null CMD": True,
            "&>>/tmp/x CMD": True,
            "{fd}>&1 CMD": True,
            "2<>/tmp/x CMD": True,
            "3<&0 bash <<A\nCMD\nA": True,
            "bash 3<&0 <<A\nCMD\nA": True,
            "runuser -u x <<A\nCMD\nA": True,
            "runuser -u x -- <<A\nCMD\nA": True,
            "runuser -u x 2>&1 <<A\nCMD\nA": True,
            "2>&1 cat <<A\nCMD\nA": False,
            "<<A cat\nCMD\nA": False,
            "<<'A' cat\nCMD\nA": False,
            "<<<'CMD' cat": False,
        }
        for form, runs in cases.items():
            for agent in self.AGENTS:
                with self.subTest(form=form, agent=agent):
                    self.assertEqual(self.evaluate(form.replace("CMD", self.PUSH), agent).action,
                                     "ask" if runs else "allow")
                    self.assertEqual(
                        self.evaluate(form.replace("CMD", self.REMOVE), agent).action,
                        "deny" if runs else "allow")
            if runs:
                with self.subTest(form=form, agent="reviewer"):
                    self.assertEqual(
                        self.evaluate(form.replace("CMD", self.PUSH), "reviewer").action, "deny")

    def test_control_operators_still_split(self):
        for form in ["true |& CMD", "sleep 1 & CMD", "true && CMD", "false || CMD",
                     "true | CMD", "true; CMD", "true 2>&1 |& CMD", "true &>/dev/null & CMD"]:
            for agent in self.AGENTS:
                with self.subTest(form=form, agent=agent):
                    self.assertEqual(self.evaluate(form.replace("CMD", self.PUSH), agent).action,
                                     "ask")
            with self.subTest(form=form, agent="reviewer"):
                self.assertEqual(
                    self.evaluate(form.replace("CMD", self.PUSH), "reviewer").action, "deny")
        self.assertEqual(policy._split("a |& b")[0], ["a", "b"])
        self.assertEqual(policy._split("a & b")[0], ["a", "b"])
        self.assertEqual(policy._split("2>&1 a >|x <&- b &>y &>>z")[0],
                         ["2>&1 a >|x <&- b &>y &>>z"])
        self.assertEqual(policy._split("a &>/dev/null & b")[0], ["a &>/dev/null", "b"])

    def test_a_backslash_does_not_end_a_substitution(self):
        # `\)` and `\`` are escaped, so the substitution goes on: the push is judged, and
        # the line ends inside it, which bash cannot parse, so a subagent is denied (#1026).
        line = 'echo "$(echo \\) ; ' + self.PUSH + ' ; echo ")"'
        for agent in self.AGENTS + ("reviewer",):
            with self.subTest(agent=agent):
                self.assertEqual(self.evaluate(line, agent).action,
                                 "ask" if agent is None else "deny")
        self.assertEqual(policy._split("echo $(echo \\) x)")[1], ["echo \\) x"])
        self.assertEqual(policy._split("echo `echo \\` x`")[1], ["echo \\` x"])
        self.assertEqual(policy._split("echo $(echo '\\') x")[1], ["echo '\\'"])


class ReadOnlyGitDirectoryTest(unittest.TestCase):
    """A read-only agent's git reads only this repository and its worktrees: another
    repository's configuration runs its own programs (#162, template ADR 0013)."""

    GIT = "g" + "it"

    def evaluate(self, command, agent="reviewer", files=None):
        files = files or {}
        return policy.evaluate(command, {}, agent=agent, read_file=files.get)

    def test_another_repository_is_denied(self):
        for cmd in ["-C /tmp/bare log", "-C ../other status", "-C x log",
                    "-C . -C /tmp/bare log", "--git-dir=/tmp/bare log", "--git-dir /tmp/bare log"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(self.GIT + " " + cmd).action, "deny")
        self.assertEqual(self.evaluate("GIT_DIR=/tmp/bare " + self.GIT + " log").action, "deny")

    def test_this_repository_and_its_worktrees_pass(self):
        files = {".git": "gitdir: /r/.git/worktrees/a\n",
                 "../b/.git": "gitdir: /r/.git/worktrees/b\n",
                 "../c/.git": "gitdir: /elsewhere/.git/worktrees/c\n"}
        self.assertEqual(self.evaluate(self.GIT + " -C . log", files=files).action, "allow")
        self.assertEqual(self.evaluate(self.GIT + " -C ../b log", files=files).action, "allow")
        self.assertEqual(self.evaluate(self.GIT + " -C ../c log", files=files).action, "deny")
        self.assertEqual(self.evaluate(self.GIT + " -C ../d log", files=files).action, "deny")

    def test_the_main_checkout_of_this_repository_passes(self):
        """From a linked worktree, the main checkout is the one whose `.git` directory is the
        worktree's common directory; a relative path resolves from the worktree's own path,
        which git records in `<common>/worktrees/<name>/gitdir` (#585)."""
        files = {".git": "gitdir: /r/.git/worktrees/a\n",
                 "/r/.git/worktrees/a/gitdir": "/r/.claude/worktrees/a/.git\n"}
        for cmd in ["-C /r log", "-C /r/ status", "-C ../../.. log", "-C ../../../ log",
                    "-C ./../../.. log"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(self.GIT + " " + cmd, files=files).action,
                                 "allow")
        # Another repository, another directory of this one, and a `..` after a name, which
        # a symlink the pull request plants could send elsewhere, are still refused.
        for cmd in ["-C /elsewhere log", "-C /r/.claude log", "-C ../.. log",
                    "-C /r/sub/.. log", "-C link/../../../.. log", "-C /r/.git log",
                    "-C /r -C sub log"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(self.GIT + " " + cmd, files=files).action,
                                 "deny")
        # Without the worktree's recorded path, only the absolute form can be judged.
        files.pop("/r/.git/worktrees/a/gitdir")
        self.assertEqual(self.evaluate(self.GIT + " -C /r log", files=files).action, "allow")
        self.assertEqual(self.evaluate(self.GIT + " -C ../../.. log", files=files).action,
                         "deny")
        # The main checkout itself has a `.git` directory, which read_file does not read.
        self.assertEqual(self.evaluate(self.GIT + " -C /r log", files={}).action, "deny")

    def test_other_callers_keep_git_dash_c(self):
        for agent in (None, "implementer"):
            with self.subTest(agent=agent):
                self.assertEqual(self.evaluate(self.GIT + " -C /tmp/bare log", agent).action,
                                 "allow")



class ProjectPolicyTest(unittest.TestCase):
    """Project-owned extensions in .agents/policy/project_policy.py (template ADR 0009)."""

    @staticmethod
    def project(rules=(), exempt=None):
        return types.SimpleNamespace(RULES=tuple(rules), exempt=exempt)

    def evaluate(self, command, project, config=None):
        return policy.evaluate(command, config or {}, project=project).action

    def test_projects_add_deny_and_ask_rules(self):
        project = self.project(rules=[policy.Rule("deny", r"^kubectl\s+delete\b", "No cluster deletes."),
                                      policy.Rule("ask", r"^terraform\s+apply\b", "Apply needs a human.")])
        self.assertEqual(self.evaluate("kubectl delete pod x", project), "deny")
        self.assertEqual(self.evaluate("terraform apply", project), "ask")
        self.assertEqual(self.evaluate("git status", project), "allow")

    def test_project_rules_cannot_allow(self):
        with self.assertRaises(ValueError):
            self.evaluate("ls", self.project(rules=[policy.Rule("allow", r"^ls", "x")]))

    def test_a_named_infrastructure_rule_can_be_exempted_narrowly(self):
        def exempt(rule_id, segment, config):
            return (rule_id == "compose-lifecycle"
                    and segment in (f"docker compose restart {s}" for s in config["services"]))
        project = self.project(exempt=exempt)
        config = {"services": ["engine"]}
        self.assertEqual(self.evaluate("docker compose restart engine", project, config), "allow")
        self.assertEqual(self.evaluate("docker compose restart db", project, config), "deny")
        self.assertEqual(self.evaluate("docker compose down", project, config), "deny")
        # One exempt segment never clears another segment of the same command.
        self.assertEqual(self.evaluate("docker compose restart engine && docker compose down",
                                       project, config), "deny")

    def test_a_project_exempts_its_own_container_restart(self):
        # The restart forms belong to the exemptable container rule (#611, template ADR 0009).
        def exempt(rule_id, segment, config):
            return rule_id == "container-termination" and segment.endswith(" restart dev-engine")
        project = self.project(exempt=exempt)
        for command in ("docker restart dev-engine", "docker container restart dev-engine"):
            with self.subTest(command=command):
                self.assertEqual(self.evaluate(command, project), "allow")
        self.assertEqual(self.evaluate("docker restart shared-engine", project), "deny")

    def test_a_project_exempts_its_own_compose_run_watch_and_service_changes(self):
        # The new forms carry the existing rule ids, so the exemption keeps working (#625).
        def exempt(rule_id, segment, config):
            return ((rule_id == "compose-lifecycle" and segment.endswith(" dev-api")
                     and (" watch " in segment or " run " in segment))
                    or (rule_id == "container-termination" and segment.endswith(" dev-web")
                        and segment.startswith(("docker service ", "docker stack "))))
        project = self.project(exempt=exempt)
        for command in ("docker compose watch dev-api", "docker compose run dev-api",
                        "docker service update --force dev-web", "docker service scale x dev-web",
                        "docker service rm dev-web", "docker stack rm dev-web"):
            with self.subTest(command=command):
                self.assertEqual(self.evaluate(command, project), "allow")
        for command in ("docker compose watch api", "docker compose run api",
                        "docker service update --force web", "docker service rm web",
                        "docker stack deploy -c f web"):
            with self.subTest(command=command):
                self.assertEqual(self.evaluate(command, project), "deny")

    def test_gates_and_repository_rules_can_never_be_exempted(self):
        project = self.project(exempt=lambda rule_id, segment, config: True)
        for command, expected in (("gh pr merge 12", "ask"), ("git tag v1.0.0", "ask"),
                                  ("git push origin dev", "ask"), ("gh issue close 4", "ask"),
                                  ("git add .", "deny"), ("git merge dev", "deny"),
                                  ("docker system prune -af", "deny")):
            with self.subTest(command=command):
                self.assertEqual(self.evaluate(command, project), expected)

    def test_only_infrastructure_rules_are_exemptable(self):
        exemptable = {rule.id for rule in policy.SHARED_RULES if rule.id in policy.EXEMPTABLE}
        self.assertEqual(exemptable, {"compose-lifecycle", "container-termination",
                                      "make-infrastructure"})
        self.assertTrue(all(rule.action == "deny" for rule in policy.SHARED_RULES
                            if rule.id in policy.EXEMPTABLE))

    def test_the_project_file_is_loaded_from_the_policy_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "project_policy.py"
            self.assertIsNone(policy.load_project_policy(path))
            path.write_text("from policy import Rule\n"
                            "RULES = [Rule('deny', r'^rm\\s+-rf\\s+/', 'No root deletes.')]\n")
            project = policy.load_project_policy(path)
            self.assertEqual(policy.evaluate("rm -rf /", {}, project=project).action, "deny")

    def test_a_broken_project_file_raises(self):
        # The adapters turn any exception into a deny: a broken extension fails closed.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "project_policy.py"
            path.write_text("this is not python\n")
            with self.assertRaises(Exception):
                policy.load_project_policy(path)


class ProjectPatternsTest(unittest.TestCase):
    def test_pair_entries_deny_with_reason(self):
        config = {"forbidden_patterns": [[r"rm\s+-rf\s+/", "No root deletes."]]}
        decision = policy.evaluate("rm -rf /", config)
        self.assertEqual(decision.action, "deny")
        self.assertIn("No root deletes.", decision.reason)

    def test_string_entries_deny(self):
        config = {"forbidden_patterns": [r"kubectl\s+delete"]}
        self.assertEqual(action("kubectl delete pod x", config), "deny")

    def test_invalid_entries_are_rejected(self):
        with self.assertRaises(ValueError):
            policy.evaluate("ls", {"forbidden_patterns": [["a", "b", "c"]]})


class BotBranchPushTest(unittest.TestCase):
    """Agents never push to a bot's branch; the maintainer handles bot PRs (#404, template ADR 0031).

    Every command the hook sees comes from an agent: the main session (agent None) and each
    subagent. The maintainer's own pushes do not pass through the hook.
    """

    AGENTS = (None, "implementer", "reviewer")
    DENIED = (
        "git push origin dependabot/npm/x",
        "git push origin HEAD:dependabot/x",
        "git push origin refs/heads/dependabot/x",
        "git push origin HEAD:refs/heads/renovate/x",
        "git push origin +dependabot/x",
        "git push origin +HEAD:dependabot/x",
        "git push --force origin dependabot/x",
        "git push -f origin renovate/x",
        "git push --force-with-lease origin dependabot/x",
        "git push --force-with-lease=dependabot/x:abc123 origin HEAD:dependabot/x",
        "git push -u origin dependabot/x",
        "git push --set-upstream origin renovate/x",
        "git push origin feat/x dependabot/y",
        "git push origin feat/x HEAD:renovate/y feat/z",
        "git push origin dependabot/x:dependabot/x",
        "git push origin --delete dependabot/x",
        "git push origin -d renovate/x",
        "git push origin :dependabot/x",
        "git push origin feat/x:dependabot/x",
        "git -C /tmp/repo push origin dependabot/x",
        "git -c push.default=current push origin dependabot/x",
        "git --git-dir=/tmp/repo/.git push origin dependabot/x",
        "env GIT_TRACE=1 git push origin dependabot/x",
        "flock /tmp/lock git push origin dependabot/x",
        "sudo -u bot git push origin dependabot/x",
        "eval git push origin dependabot/x",
        "sh -c 'git push origin dependabot/x'",
        "bash -c \"git push origin HEAD:renovate/x\"",
        "timeout 60 git push origin dependabot/x",
        "git status && git push origin dependabot/x",
        "git push origin 'dependabot/x'",
        # git resolves a destination without refs/ against the remote's refs, so
        # heads/dependabot/x updates refs/heads/dependabot/x (#404 review).
        "git push origin HEAD:heads/dependabot/x",
        "git push origin +HEAD:heads/dependabot/x",
        "git push origin heads/dependabot/x",
        "git push origin HEAD:heads/renovate/x",
        "git push origin +HEAD:heads/renovate/x",
        "git push origin :heads/dependabot/x",
    )
    UNCHANGED = (
        ("git push origin feat/ticket-23.2-bot-branch-push-deny", "allow"),
        ("git push -u origin feat/x", "allow"),
        ("git push origin HEAD:refs/heads/feat/x", "allow"),
        ("git push origin feat/dependabot-notes", "allow"),
        ("git push origin feat/x-renovate/y", "allow"),
        ("git push origin xdependabot/y", "allow"),
        ("git push origin dependabot/x:feat/y", "allow"),  # a bot branch as the source only
        ("git fetch origin dependabot/x", "allow"),
        ("git switch dependabot/x", "allow"),
        ("git log origin/dependabot/x", "allow"),
        ("git push origin main", "ask"),
        ("git push origin dev", "ask"),
        ("git push --tags origin", "ask"),
    )
    # The policy cannot know the remote branch of these: git takes it from the upstream or
    # push.default, so they ask (#410), whether or not the bot-branch rule is on.
    UNKNOWN_DESTINATION = ("git push", "git push origin", "git push origin HEAD",
                           "git push --force", "git push -u origin HEAD")

    def decide(self, command, config=None, agent=None, project=None):
        return policy.evaluate(command, {} if config is None else config, agent=agent,
                               project=project)

    def test_every_push_form_to_a_bot_branch_is_denied_naming_the_adr(self):
        for agent in self.AGENTS:
            for command in self.DENIED:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":  # the reviewer's read-only denial comes first
                        self.assertIn("template ADR 0031", decision.reason)
                        self.assertIn("bot", decision.reason)

    def test_other_pushes_keep_their_decision(self):
        for agent in (None, "implementer"):
            for command, expected in self.UNCHANGED:
                with self.subTest(agent=agent, command=command):
                    self.assertEqual(self.decide(command, agent=agent).action, expected)

    def test_a_push_without_a_named_destination_asks(self):
        for command in self.UNKNOWN_DESTINATION:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command).action, "ask")

    def test_the_template_config_lists_the_default_prefixes(self):
        self.assertEqual(policy.load_config()["bot_branch_prefixes"],
                         ["dependabot/", "renovate/"])
        self.assertEqual(policy.DEFAULT_BOT_BRANCH_PREFIXES, ("dependabot/", "renovate/"))

    def test_configured_prefixes_replace_the_default(self):
        config = {"bot_branch_prefixes": ["deps/", "a.b/"]}
        self.assertEqual(self.decide("git push origin deps/x", config).action, "deny")
        self.assertEqual(self.decide("git push origin HEAD:a.b/x", config).action, "deny")
        # A prefix is matched literally, not as a pattern.
        self.assertEqual(self.decide("git push origin axb/x", config).action, "allow")
        self.assertEqual(self.decide("git push origin dependabot/x", config).action, "allow")

    def test_an_empty_list_turns_the_rule_off(self):
        config = {"bot_branch_prefixes": []}
        self.assertEqual(self.decide("git push origin dependabot/x", config).action, "allow")
        self.assertEqual(self.decide("git push origin dev", config).action, "ask")

    def test_a_malformed_value_fails_closed_to_the_default_prefixes(self):
        # A typo never turns the rule off: the default prefixes stay denied, and every valid
        # entry of a list is kept with them.
        for value in ("dependabot/", None, 1, True, {"dependabot/": 1}, [1], [""], ["  "],
                      [None, "deps/"], ["deps/", ["x"]]):
            with self.subTest(value=value):
                config = {"bot_branch_prefixes": value}
                for command in ("git push origin dependabot/x", "git push origin renovate/x"):
                    self.assertEqual(self.decide(command, config).action, "deny")
                self.assertEqual(self.decide("git push origin feat/x", config).action, "allow")
        config = {"bot_branch_prefixes": ["deps/", 3]}
        self.assertEqual(self.decide("git push origin deps/x", config).action, "deny")

    def test_a_project_cannot_exempt_the_rule(self):
        project = types.SimpleNamespace(RULES=(), exempt=lambda rule_id, segment, config: True)
        self.assertEqual(self.decide("git push origin dependabot/x", project=project).action,
                         "deny")
        self.assertNotIn(policy.BOT_BRANCH_RULE_ID, policy.EXEMPTABLE)

    def test_only_bot_branch_pushes_change_when_the_rule_is_on(self):
        # The differential check (#404): with the rule off ([]) the policy decides as before
        # it; turning it on changes only the pushes to a bot branch, for every caller.
        corpus = list(self.DENIED) + [c for c, _ in self.UNCHANGED] + list(
            self.UNKNOWN_DESTINATION) + [
            "git status", "git add README.md", "git add .", "git merge dev", "gh pr merge 3",
            "git tag v1", "gh pr view 3", "gh pr comment 3 --body x", "docker compose down",
            "git commit -m 'push to dependabot/x'", "echo git push origin dependabot/x",
            "git push origin main dependabot/x"]
        for agent in self.AGENTS:
            for command in corpus:
                with self.subTest(agent=agent, command=command):
                    off = self.decide(command, {"bot_branch_prefixes": []}, agent)
                    on = self.decide(command, {}, agent)
                    if command in self.DENIED or command == "git push origin main dependabot/x":
                        self.assertEqual(on.action, "deny")
                    else:
                        self.assertEqual(on, off)

    def test_settings_mirror_the_default_prefixes(self):
        settings = json.loads((Path(__file__).resolve().parents[3] / ".claude"
                               / "settings.json").read_text())
        deny = settings["permissions"]["deny"]
        for prefix in policy.DEFAULT_BOT_BRANCH_PREFIXES:
            with self.subTest(prefix=prefix):
                self.assertIn(f"Bash(git push origin {prefix}*)", deny)


class TagPushTest(unittest.TestCase):
    """A push whose destination is a tag asks, as `--tags` does (#411, AGENTS.md Section 5).

    The destination is read as the bot-branch and dev/main rules read it (#404): the part of
    a refspec after its colon, or a refspec without one, after an optional `+`. git resolves
    a destination without `refs/` against the remote's refs, so `tags/v1` names
    refs/tags/v1. A bare name (`git push origin v1`) may be a branch or a tag, and the policy
    does not see local refs: it asks when the name reads as a release version (`v1`,
    `v1.2.3`), the form release tags take, and leaves every other bare name to git.
    """

    AGENTS = (None, "implementer", "reviewer")
    ASKED = (
        "git push origin HEAD:refs/tags/v1",
        "git push origin v1:refs/tags/v1",
        "git push origin +HEAD:refs/tags/v1",
        "git push origin +refs/tags/v1",
        "git push origin refs/tags/v1",
        "git push origin tags/v1",
        "git push origin +tags/v1",
        "git push origin HEAD:tags/v1",
        "git push origin +HEAD:tags/v1.2.3",
        "git push origin :refs/tags/v1",
        "git push origin :tags/v1",
        "git push origin --delete refs/tags/v1",
        "git push origin --delete tags/v1",
        "git push origin -d tags/v1",
        "git push --delete origin tags/x",
        "git push origin 'refs/tags/*:refs/tags/*'",
        "git push origin feat/x HEAD:refs/tags/v1",
        "git push --follow-tags origin feat/x",
        "git push --tags",
        "git push -f origin HEAD:tags/nightly",
        # A bare name that reads as a release version (vX.Y.Z and its shorter forms).
        "git push origin v1",
        "git push origin v1.2.3",
        "git push origin +v1.2.3",
        "git push origin HEAD:v1.2.3",
        "git push origin :v1.2.3",
        "git push origin --delete v1.2.3",
        "git push origin -d v0.20.0",
        "git push origin feat/x v0.20.0",
        # Through the runners and global options the policy unwraps.
        "env GIT_TRACE=1 git push origin HEAD:refs/tags/v1",
        "flock /tmp/lock git push origin tags/v1",
        "sudo -u bot git push origin :refs/tags/v1",
        "eval git push origin HEAD:tags/v1",
        "sh -c 'git push origin v1:refs/tags/v1'",
        "bash -c \"git push origin --delete tags/v1\"",
        "timeout 60 git push origin v0.20.0",
        "git -C /tmp/repo push origin HEAD:refs/tags/v1",
        "git -c push.default=current push origin tags/v1",
        "git status && git push origin HEAD:refs/tags/v1",
    )
    UNCHANGED = (
        ("git push origin feat/x", "allow"),
        ("git push -u origin fix/ticket-23.3-tag-push-refspec", "allow"),
        ("git push origin HEAD:refs/heads/feat/x", "allow"),
        # A branch whose name starts with tags: refs/heads/ names the branch namespace.
        ("git push origin refs/heads/tags/x", "allow"),
        ("git push origin HEAD:refs/heads/tags/x", "allow"),
        ("git push origin heads/tags/x", "allow"),
        ("git push origin heads/tagsx", "allow"),
        ("git push origin tagsx", "allow"),
        ("git push origin feat/tags/x", "allow"),
        ("git push origin HEAD:feat/tags/x", "allow"),
        # A tag as the source only: the destination is a branch.
        ("git push origin tags/v1:feat/x", "allow"),
        ("git push origin v1:feat/x", "allow"),
        # Bare names that do not read as a release version.
        ("git push origin v2-feature", "allow"),
        ("git push origin release/v1.2", "allow"),
        ("git push origin feat/v1", "allow"),
        ("git push origin xv1", "allow"),
        ("git push origin v1x", "allow"),
        ("git push origin version1", "allow"),
        ("git fetch origin tags/v1", "allow"),
        ("git fetch origin refs/tags/v1:refs/tags/v1", "allow"),
        ("git log v1.2.3", "allow"),
        ("git switch -c v1-notes", "allow"),
        ("git commit -m 'git push origin HEAD:refs/tags/v1'", "allow"),
        ("echo git push origin tags/v1", "allow"),
        ("git push origin main", "ask"),
        ("git push origin dev", "ask"),
        ("git push origin dependabot/x", "deny"),
    )

    def decide(self, command, agent=None):
        return policy.evaluate(command, {}, agent=agent)

    def test_every_tag_push_form_asks_naming_the_release_tag_message(self):
        for agent in (None, "implementer"):
            for command in self.ASKED:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, "ask")
                    self.assertIn("Pushing tags", decision.reason)
                    self.assertIn(policy._RELEASE_TAG_MESSAGE.strip(), decision.reason)

    def test_the_reviewer_is_still_denied_every_push(self):
        for command in self.ASKED:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, "reviewer").action, "deny")

    def test_other_commands_keep_their_decision(self):
        for agent in (None, "implementer"):
            for command, expected in self.UNCHANGED:
                with self.subTest(agent=agent, command=command):
                    self.assertEqual(self.decide(command, agent).action, expected)

    def test_a_tag_push_to_a_bot_branch_stays_denied(self):
        for agent in self.AGENTS:
            for command in ("git push origin dependabot/x HEAD:refs/tags/v1",
                            "git push origin tags/v1 renovate/x",
                            "git push origin v1.2.3 HEAD:dependabot/x"):
                with self.subTest(agent=agent, command=command):
                    self.assertEqual(self.decide(command, agent).action, "deny")


class QuotedPushDestinationTest(unittest.TestCase):
    """The push rules read a destination the policy rewrote in single quotes (#411).

    Before the rules run, the policy writes a word that holds `* ? [ ~ ^ {` in single quotes
    (`refs/tags/*` becomes `'refs/tags/*'`, `HEAD~1:main` becomes `'HEAD~1:main'`). The tag
    ask, the dev/main ask, and the bot-branch deny each read a destination through that
    quote. A glob destination that can name dev or main asks as dev or main does.
    """

    TAG_ASKED = (
        "git push origin refs/tags/*",
        'git push origin "refs/tags/*"',
        'git push origin "+refs/tags/*"',
        'git push origin "tags/*"',
        "git push origin tags/v*",
        'git push origin --delete "refs/tags/v*"',
        "git push origin HEAD~1:v1.2.3",
        "git push origin HEAD^:v1",
        "git push origin @{u}:v1.2.3",
        "git push origin 'HEAD~1:refs/tags/v1'",
        "git push origin HEAD~1:tags/v1",
        "sh -c 'git push origin HEAD~1:v1.2.3'",
    )
    DEV_MAIN_ASKED = (
        "git push origin HEAD~1:main",
        "git push origin HEAD^:dev",
        "git push origin @{u}:main",
        "git push origin HEAD~1:refs/heads/main",
        "git push origin +HEAD~1:heads/dev",
        "git push origin 'refs/heads/ma*'",
        "bash -c \"git push origin HEAD~1:main\"",
    )
    BOT_DENIED = (
        'git push origin "dependabot/*"',
        "git push origin 'renovate/*'",
        "git push origin 'refs/heads/dependabot/*'",
        "git push origin HEAD~1:dependabot/x",
        "git push origin 'feat/*:dependabot/*'",
        "git push origin --delete 'dependabot/*'",
        # A glob whose literal prefix is a prefix of a bot branch's ref can match one too
        # (#410), so these, which asked as dev/main pushes, are denied.
        'git push origin "refs/heads/*:refs/heads/*"',
        "git push origin 'refs/heads/*'",
        "git push origin 'heads/*'",
        "git push origin 'refs/*:refs/*'",
        "git push origin '*:*'",
        "git push origin 'refs/heads/*n'",
        "git push origin 'feat/*:d*'",
        "git push origin --delete 'refs/heads/*'",
    )
    UNCHANGED = (
        ("git push origin feature/tags-ui", "allow"),
        ("git push origin version1", "allow"),
        ("git push origin 'feature/*'", "allow"),
        ("git push origin 'refs/heads/feature/*'", "allow"),
        ("git push origin HEAD~1:feat/x", "allow"),
        ("git push origin 'HEAD~1:refs/heads/feat/x'", "allow"),
        ("git push origin 'refs/heads/mainline*'", "allow"),
        ("git push origin 'refs/heads/devx/*'", "allow"),
        ("git push origin 'refs/tags/*:refs/heads/feat/*'", "ask"),
        ("git show 'refs/tags/v*'", "allow"),
        ("git log 'HEAD~1:main'", "allow"),
        ("git fetch origin 'refs/tags/*:refs/tags/*'", "allow"),
        ("git fetch origin 'refs/heads/*:refs/remotes/origin/*'", "allow"),
        ("git commit -m 'git push origin HEAD~1:main'", "allow"),
    )

    def decide(self, command, agent=None):
        return policy.evaluate(command, {}, agent=agent)

    def test_quoted_tag_destinations_ask_as_a_tag_push(self):
        for agent in (None, "implementer"):
            for command in self.TAG_ASKED:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, "ask")
                    self.assertIn("Pushing tags", decision.reason)

    def test_quoted_and_glob_dev_main_destinations_ask(self):
        for agent in (None, "implementer"):
            for command in self.DEV_MAIN_ASKED:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, "ask")
                    self.assertIn("Pushing to dev or main", decision.reason)

    def test_quoted_bot_branch_destinations_are_denied(self):
        for agent in (None, "implementer", "reviewer"):
            for command in self.BOT_DENIED:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertIn("bot's branch", decision.reason)

    def test_the_reviewer_is_still_denied_every_push(self):
        for command in self.TAG_ASKED + self.DEV_MAIN_ASKED:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, "reviewer").action, "deny")

    def test_other_quoted_words_keep_their_decision(self):
        for agent in (None, "implementer"):
            for command, expected in self.UNCHANGED:
                with self.subTest(agent=agent, command=command):
                    self.assertEqual(self.decide(command, agent).action, expected)


class UnnamedPushDestinationTest(unittest.TestCase):
    """Pushes that do not name their branch on the command line ask (#410).

    The push rules judge the destination a `git push` writes on the command line. These update
    a ref without naming it there, so they ask, or are denied when they name a bot's branch:
    `git send-pack`, a contents API write, a `remote.<name>.push` setting, a destination from
    a variable or a command substitution, a push without a destination (git takes it from the
    checkout's configuration), and a glob whose literal prefix is a prefix of a tag's, dev's,
    main's, or a bot branch's ref.
    """

    AGENTS = (None, "implementer", "reviewer")
    JSON_INPUT = "/tmp/contents.json"
    FILES = {JSON_INPUT: '{"message": "m", "content": "eA==", "branch": "main"}'}
    SEND_PACK = (
        "git send-pack origin feat/x",
        "git send-pack git@github.com:o/r.git refs/heads/main",
        "git send-pack --all origin",
        "git -C /tmp/r send-pack origin HEAD:refs/heads/x",
        "sh -c 'git send-pack origin HEAD:refs/tags/v1'",
    )
    CONTENTS = (
        "gh api -X PUT repos/o/r/contents/a.txt -f message=m -f content=eA== -f branch=main",
        "gh api --method PUT repos/o/r/contents/a.txt -F branch=feat/x -f message=m",
        "gh api --method=PUT repos/o/r/contents/a.txt -f branch=dev -f message=m",
        "gh api -XPUT /repos/o/r/contents/docs/a.md -f branch=feat/x -f message=m",
        "gh api repos/o/r/contents/a.txt --field branch=dev -f message=m",
        "gh api repos/o/r/contents/a.txt --raw-field branch=x -f message=m",
        "gh api -X DELETE repos/o/r/contents/a.txt -f sha=abc -f message=m -f branch=x",
        "gh api -X put repos/o/r/contents/a.txt -f message=m -f branch=x",
        # Without a branch, the write goes to the repository's default branch.
        "gh api -X PUT repos/o/r/contents/a.txt -f message=m -f content=eA==",
        f"gh api -X PUT repos/o/r/contents/a.txt --input {JSON_INPUT}",
    )
    CONFIG = (
        "git config remote.origin.push refs/heads/x:refs/heads/main",
        "git config --add remote.origin.push HEAD:feat/x",
        "git config set remote.origin.push HEAD:x",
        "git config --global remote.origin.push x",
        "git config Remote.Origin.Push HEAD:feat/x",
        "git -c remote.origin.push=HEAD:main push origin feat/x",
        "git -c remote.origin.push=HEAD:feat/x push origin feat/x",
        "git --config-env=remote.origin.push=REFSPEC push origin feat/x",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.push GIT_CONFIG_VALUE_0=HEAD:main "
        "git push origin feat/x",
        "git clone -c remote.origin.push=HEAD:main https://example.com/r.git",
        "git config remote.origin.push x:main && git push origin x",
    )
    EXPANDED = (
        "git push origin HEAD:$b",
        'git push origin "HEAD:${BRANCH}"',
        'git push origin "HEAD:$(git rev-parse --abbrev-ref HEAD)"',
        "git push origin HEAD:`echo main`",
        "git push origin $(echo main)",
        'git push origin "$b"',
        "git push origin +HEAD:refs/heads/$b",
        'git push -u origin "$BRANCH"',
        'git push origin "$(cat f)"',
    )
    BARE = (
        "git push",
        "git push origin",
        "git push origin HEAD",
        "git push -u origin HEAD",
        "git push --set-upstream origin HEAD",
        "git push --force",
        "git push -f origin",
        "git push origin +HEAD",
        "git push origin @",
        "git push origin :",
        "git push origin +:",
        "git push origin HEAD:",
        "git push -o ci.skip origin",
        "git push --push-option ci.skip origin",
        "git push -uo ci.skip origin",
        "git push --branches origin",
        "git -C /tmp/r push",
        "git status && git push",
        "sh -c 'git push origin HEAD'",
    )
    GLOB_TAG = (
        "git push origin 'refs/t*'",
        "git push origin 'HEAD:refs/ta*'",
        "git push origin 'v1.*'",
        "git push origin 'HEAD:v*'",
    )
    GLOB_DEV_MAIN = (
        "git push origin 'refs/heads/m*'",
        "git push origin 'HEAD:ma*'",
        "git push origin 'refs/heads/mai*/x'",
    )
    DENIED = (
        # Globs whose literal prefix is a prefix of a bot branch's ref, or empty.
        "git push origin 'refs/heads/d*/x'",
        "git push origin '*/v1.2.3'",
        "git push origin '*'",
        "git push origin 'HEAD:r*'",
        "git push origin 'heads/dep*'",
        "git push origin 'refs/h*:refs/h*'",
        # The other forms, naming a bot branch.
        "git send-pack origin HEAD:dependabot/x",
        "git send-pack origin refs/heads/renovate/x",
        "gh api -X PUT repos/o/r/contents/a.txt -f branch=dependabot/x -f message=m",
        "gh api --method PUT repos/o/r/contents/a.txt -F branch=refs/heads/renovate/x "
        "-f message=m",
        "gh api repos/o/r/contents/a.txt -fbranch=dependabot/x -f message=m",
        "git config remote.origin.push HEAD:dependabot/x",
        "git -c remote.origin.push=refs/heads/x:refs/heads/renovate/y push origin x",
    )
    UNCHANGED = (
        ("git push -u origin fix/ticket-25.1-unnamed-push-destinations", "allow"),
        ("git push origin fix/x", "allow"),
        ("git push origin HEAD:refs/heads/fix/ticket-25.1-x", "allow"),
        ("git push origin HEAD:fix/x", "allow"),
        ("git push --force-with-lease=fix/x:abc origin HEAD:refs/heads/fix/x", "allow"),
        ("git push origin --delete fix/x", "ask"),  # the remote delete gate (#462)
        ("git push -o ci.skip origin fix/x", "allow"),
        ("git push --push-option=ci.skip origin fix/x", "allow"),
        ("git push origin 'fix/ticket-*'", "allow"),
        ("git push origin 'refs/heads/feature/*'", "allow"),
        ('git push origin "$SHA:refs/heads/fix/x"', "ask"),  # an empty source deletes (#462)
        ('git push "$REMOTE" HEAD:refs/heads/fix/x', "allow"),
        ("git -c push.default=current push origin fix/x", "allow"),
        ("git config --get remote.origin.push", "allow"),
        ("git config --get-all remote.origin.push", "allow"),
        ("git config remote.origin.push", "allow"),
        ("git config --unset remote.origin.push", "allow"),
        ("git config remote.origin.pushurl git@github.com:o/r.git", "allow"),
        ("git config remote.origin.url git@github.com:o/r.git", "allow"),
        ("git fetch origin", "allow"),
        ("git pull", "allow"),
        ("git log origin/main", "allow"),
        ("gh api repos/o/r/contents/a.txt", "allow"),
        ("gh api 'repos/o/r/contents/a.txt?ref=main'", "allow"),
        ("gh api -X GET repos/o/r/contents/a.txt -f ref=main", "allow"),
        ("gh api repos/o/r/contents/a.txt --jq .sha", "allow"),
        ("python3 scripts/rebase_ticket.py fix/x", "allow"),
        ("python3 scripts/rebase_ticket.py fix/x --resolved abc123", "allow"),
        ("python3 scripts/agent_merge.py 12", "allow"),
        ("git commit -m 'git push origin HEAD:$b'", "allow"),
        ("echo git push", "allow"),
        ("git push origin main", "ask"),
        ("git push origin dependabot/x", "deny"),
    )

    def decide(self, command, agent=None):
        return policy.evaluate(command, {}, agent=agent, read_file=self.FILES.get)

    def assert_asked(self, commands, phrase):
        for agent in (None, "implementer"):
            for command in commands:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, "ask")
                    self.assertIn(phrase, decision.reason)
        for command in commands:
            with self.subTest(agent="reviewer", command=command):
                self.assertEqual(self.decide(command, "reviewer").action, "deny")

    def test_send_pack_asks(self):
        self.assert_asked(self.SEND_PACK, "git send-pack")

    def test_send_pack_help_keeps_the_base_decision(self):
        # Asking for help sends nothing: the decision is the one before the rule, for every caller.
        for command in ("git send-pack -h", "git send-pack --help"):
            for agent in (None, "implementer", "reviewer"):
                with self.subTest(agent=agent, command=command):
                    self.assertEqual(self.decide(command, agent).action, "allow")

    def test_send_pack_help_with_other_arguments_asks(self):
        # Any argument besides the help flag makes it a real send-pack.
        for command in ("git send-pack -h origin main", "git send-pack origin --help"):
            for agent in (None, "implementer"):
                with self.subTest(agent=agent, command=command):
                    self.assertEqual(self.decide(command, agent).action, "ask")
            with self.subTest(agent="reviewer", command=command):
                self.assertEqual(self.decide(command, "reviewer").action, "deny")

    def test_contents_api_writes_ask(self):
        self.assert_asked(self.CONTENTS, "contents API")

    def test_push_refspec_settings_ask(self):
        self.assert_asked(self.CONFIG, "remote.<name>.push")

    def test_expanded_destinations_ask(self):
        self.assert_asked(self.EXPANDED, "does not name its destination")

    def test_pushes_without_a_destination_ask(self):
        self.assert_asked(self.BARE, "does not name its destination")

    def test_globs_that_can_match_a_tag_ask_as_a_tag_push(self):
        self.assert_asked(self.GLOB_TAG, "Pushing tags")

    def test_globs_that_can_match_dev_or_main_ask(self):
        self.assert_asked(self.GLOB_DEV_MAIN, "Pushing to dev or main")

    def test_forms_naming_a_bot_branch_are_denied(self):
        for agent in self.AGENTS:
            for command in self.DENIED:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertIn("template ADR 0031", decision.reason)

    def test_with_the_bot_rule_off_bot_globs_ask(self):
        config = {"bot_branch_prefixes": []}
        for command in ("git push origin 'refs/heads/d*/x'", "git push origin '*'",
                        "git config remote.origin.push HEAD:dependabot/x"):
            with self.subTest(command=command):
                self.assertEqual(policy.evaluate(command, config).action, "ask")
        self.assertEqual(policy.evaluate("git push origin 'r*'", config).action, "ask")
        self.assertEqual(policy.evaluate("git push origin 'x*'", config).action, "allow")

    def test_other_commands_keep_their_decision(self):
        for agent in (None, "implementer"):
            for command, expected in self.UNCHANGED:
                with self.subTest(agent=agent, command=command):
                    self.assertEqual(self.decide(command, agent).action, expected)


class PushResidualsTest(unittest.TestCase):
    """The residual push paths of template ADR 0036 Decision 4 (#440, template ADR 0045).

    A git command run by its helper path (`git-push`, `$(git --exec-path)/git-send-pack`) is
    judged as `git <subcommand>`; setting an upstream (`git branch -u`, `--set-upstream-to`,
    `--track`, `branch.<name>.merge`) is judged as a push to it, since with
    push.default=upstream a push of the branch goes there, and setting push.default to
    upstream asks; a contents write whose JSON `--input` names a bot branch is denied; and a
    lower-case `head` destination is judged like `HEAD`.
    """

    AGENTS = (None, "implementer")
    BOT_INPUT = "/tmp/bot-contents.json"
    MAIN_INPUT = "/tmp/main-contents.json"
    PLAIN_INPUT = "/tmp/plain-contents.json"
    FILES = {
        BOT_INPUT: '{"message": "m", "content": "eA==", "branch": "dependabot/npm/x"}',
        MAIN_INPUT: '{"message": "m", "content": "eA==", "branch": "main"}',
        PLAIN_INPUT: '{"message": "m", "content": "eA==", "branch": "fix/x"}',
        "/tmp/heads-bot.json": '{"message": "m", "branch": "refs/heads/renovate/y"}',
    }
    # (command, decision, phrase of the reason) for the main session and the implementer.
    JUDGED = (
        # Helper paths.
        ("git-push origin main", "ask", "Pushing to dev or main"),
        ("/usr/lib/git-core/git-push origin HEAD:dev", "ask", "Pushing to dev or main"),
        ('"$(git --exec-path)/git-push" origin main', "ask", "Pushing to dev or main"),
        ("$(git --exec-path)/git-push origin main", "ask", "Pushing to dev or main"),
        ("git-push origin v1.2.3", "ask", "Pushing tags"),
        ("git-push", "ask", "does not name its destination"),
        ("git-push origin HEAD", "ask", "does not name its destination"),
        ("env git-push origin main", "ask", "Pushing to dev or main"),
        ("sh -c 'git-push origin main'", "ask", "Pushing to dev or main"),
        ("git-send-pack origin feat/x", "ask", "git send-pack"),
        ("/usr/lib/git-core/git-send-pack origin feat/x", "ask", "git send-pack"),
        ('"$(git --exec-path)/git-send-pack" origin feat/x', "ask", "git send-pack"),
        ("git-push origin dependabot/x", "deny", "template ADR 0031"),
        ("/usr/lib/git-core/git-push origin HEAD:renovate/x", "deny", "template ADR 0031"),
        ("git-send-pack origin refs/heads/dependabot/x", "deny", "template ADR 0031"),
        # The other git gates by their helper path.
        ("git-tag v1.2.3", "ask", "Creating or deleting tags"),
        ("git-merge main", "deny", "Local merges"),
        ("git-config remote.origin.push HEAD:main", "ask", "remote.<name>.push"),
        # Upstreams.
        ("git branch -u origin/main", "ask", "Pushing to dev or main"),
        ("git branch -uorigin/dev", "ask", "Pushing to dev or main"),
        ("git branch -u origin/main feat/x", "ask", "Pushing to dev or main"),
        ("git branch --set-upstream-to=origin/main", "ask", "Pushing to dev or main"),
        ("git branch --set-upstream-to origin/dev feat/x", "ask", "Pushing to dev or main"),
        ("git branch --set-upstream-to=refs/remotes/origin/main", "ask",
         "Pushing to dev or main"),
        ("git branch --set-up=origin/main", "ask", "Pushing to dev or main"),
        ("git branch --track x origin/main", "ask", "Pushing to dev or main"),
        ("git branch -t x origin/dev", "ask", "Pushing to dev or main"),
        ("git switch -c x --track origin/main", "ask", "Pushing to dev or main"),
        ("git checkout -b x --track origin/dev", "ask", "Pushing to dev or main"),
        ("git checkout -t origin/main", "ask", "Pushing to dev or main"),
        ("git -C /tmp/r branch -u origin/main", "ask", "Pushing to dev or main"),
        ("git config branch.feat/x.merge refs/heads/main", "ask", "Pushing to dev or main"),
        ("git config --global branch.x.merge dev", "ask", "Pushing to dev or main"),
        ("git -c branch.feat/x.merge=refs/heads/main push origin feat/x", "ask",
         "Pushing to dev or main"),
        ('git branch -u "$UPSTREAM"', "ask", "upstream"),
        ("git branch -u $(git rev-parse --abbrev-ref @{u})", "ask", "upstream"),
        ('git config branch.x.merge "$M"', "ask", "upstream"),
        ("git --config-env=branch.x.merge=M push origin x", "ask", "upstream"),
        ("git config push.default upstream", "ask", "upstream"),
        ("git config --global push.default Tracking", "ask", "upstream"),
        ("git -c push.default=upstream push origin feat/x", "ask", "upstream"),
        ("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=push.default GIT_CONFIG_VALUE_0=upstream "
         "git push origin feat/x", "ask", "upstream"),
        ('git config push.default "$MODE"', "ask", "upstream"),
        ("git branch -u origin/dependabot/x", "deny", "template ADR 0031"),
        ("git branch --set-upstream-to=origin/renovate/x feat/x", "deny", "template ADR 0031"),
        ("git switch -c x --track origin/dependabot/x", "deny", "template ADR 0031"),
        ("git config branch.x.merge refs/heads/dependabot/x", "deny", "template ADR 0031"),
        # A contents write whose JSON input names a branch.
        (f"gh api -X PUT repos/o/r/contents/a.txt --input {BOT_INPUT}", "deny",
         "template ADR 0031"),
        ("gh api -X PUT repos/o/r/contents/a.txt --input /tmp/heads-bot.json", "deny",
         "template ADR 0031"),
        (f"gh api --method PUT /repos/o/r/contents/docs/a.md --input={BOT_INPUT}", "deny",
         "template ADR 0031"),
        (f"gh api -X PUT repos/o/r/contents/a.txt --input {MAIN_INPUT}", "ask", "contents API"),
        (f"gh api -X PUT repos/o/r/contents/a.txt --input {PLAIN_INPUT}", "ask",
         "contents API"),
        # A lower-case head.
        ("git push origin head", "ask", "does not name its destination"),
        ("git push origin +head", "ask", "does not name its destination"),
        ("git push -u origin Head", "ask", "does not name its destination"),
    )
    UNCHANGED = (
        ("git-push origin fix/x", "allow"),
        ("git-log --oneline -3", "allow"),
        ("git branch -u origin/fix/x", "allow"),
        ("git branch --set-upstream-to=origin/feat/sprint-28-x", "allow"),
        ("git branch --unset-upstream", "allow"),
        ("git branch --no-track x origin/main", "allow"),
        ("git branch -d fix/x", "allow"),
        ("git branch -r --merged origin/dev", "allow"),
        ("git branch --contains abc123", "allow"),
        ("git switch -c fix/x origin/feat/sprint-28-x", "allow"),
        ("git switch -c chore/hotfix-1.2.4-into-dev origin/main", "allow"),
        ("git switch --detach origin/fix/x", "allow"),
        ("git checkout --theirs a.txt", "allow"),
        ("git checkout -b fix/x", "allow"),
        ("git config branch.fix/x.merge refs/heads/fix/x", "allow"),
        ("git config --get branch.x.merge", "allow"),
        ("git config branch.x.merge", "allow"),
        ("git config --unset branch.x.merge", "allow"),
        ("git config push.default current", "allow"),
        ("git config --get push.default", "allow"),
        ("git -c push.default=simple push origin fix/x", "allow"),
        ("git push -u origin fix/x", "allow"),
        ("git push origin HEAD:refs/heads/fix/x", "allow"),
        ("git push origin x:head", "allow"),
        ("gh api repos/o/r/contents/a.txt --jq .sha", "allow"),
        ("git push origin main", "ask"),
        ("git push origin dependabot/x", "deny"),
    )

    def decide(self, command, agent=None, config=None):
        return policy.evaluate(command, {} if config is None else config, agent=agent,
                               read_file=self.FILES.get)

    def test_each_residual_form_is_judged(self):
        for agent in self.AGENTS:
            for command, action, phrase in self.JUDGED:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, action)
                    self.assertIn(phrase, decision.reason)

    def test_the_reviewer_is_denied_each_form(self):
        for command, _, _ in self.JUDGED:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, "reviewer").action, "deny")

    def test_other_commands_keep_their_decision(self):
        for agent in self.AGENTS:
            for command, expected in self.UNCHANGED:
                with self.subTest(agent=agent, command=command):
                    self.assertEqual(self.decide(command, agent).action, expected)

    def test_the_reviewer_is_still_denied_a_helper_path_read(self):
        for command in ("git-log --oneline -3", "/usr/lib/git-core/git-status"):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, "reviewer").action, "deny")

    def test_with_the_bot_rule_off_the_bot_forms_keep_their_other_decision(self):
        config = {"bot_branch_prefixes": []}
        for command, expected in (
                ("git-push origin dependabot/x", "allow"),
                ("git branch -u origin/dependabot/x", "allow"),
                (f"gh api -X PUT repos/o/r/contents/a.txt --input {self.BOT_INPUT}", "ask")):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, config=config).action, expected)


class RemoteDeleteGateTest(unittest.TestCase):
    """A push that deletes a remote ref asks for every caller (#462, template ADR 0046).

    The forms: `--delete` (abbreviated too) and `-d`, alone or in a group of short flags; a
    refspec with an empty source (`:<ref>`, `+:<ref>`); `--prune` and `--mirror`, which delete
    the remote refs without a local counterpart; and `git http-push -d`/`-D`. They are judged
    through global options, `cd <dir> &&`, wrappers, and helper paths, as every push rule is.
    """

    AGENTS = (None, "implementer", "integrator")
    PHRASE = "Deleting a remote ref"
    DELETES = (
        "git push origin --delete x",
        "git push --delete origin x",
        "git push origin --delete x y",
        "git push origin --del x",
        "git push origin --de x",
        "git push -d origin x",
        "git push origin -d x",
        "git push -fd origin x",
        "git push -df origin x",
        "git push -u -d origin x",
        "git push --force -d origin x",
        "git push origin :x",
        "git push origin +:x",
        "git push origin :refs/heads/x",
        "git push origin :x :y",
        "git push origin fix/a :x",
        "git push --prune origin 'refs/heads/feat/*:refs/heads/feat/*'",
        "git push --pru origin fix/x",
        "git -C /tmp/r push origin --delete x",
        "git -C /tmp/r push origin :x",
        "git --no-pager push -d origin x",
        "cd /tmp/r && git push origin --delete x",
        "cd /tmp/r && git push origin :x",
        "env git push origin --delete x",
        "sudo git push origin -d x",
        "sh -c 'git push origin --delete x'",
        "git-push origin --delete x",
        "/usr/lib/git-core/git-push origin :x",
        '"$(git --exec-path)/git-push" origin -d x',
        "git http-push -d https://example.com/r.git x",
        "git http-push -D https://example.com/r.git x",
        # A source the policy cannot read, which deletes the destination when it is empty.
        'git push origin "$SRC":x',
        "git push origin +${SRC}:refs/heads/x",
        'git push origin "$(cat f)":refs/heads/x',
        "git push origin `cat f`:x",
    )
    # Forms another gate already asks for, with the reason it gives first.
    OTHER_ASKS = (
        ("git push --mirror origin", "Pushing to dev or main"),
        ("git push origin --delete main", "Pushing to dev or main"),
        ("git push origin :dev", "Pushing to dev or main"),
        ("git push origin --delete v1.2.3", "Pushing tags"),
    )
    UNCHANGED = (
        ("git push origin x", "allow"),
        ("git push -u origin fix/x", "allow"),
        ("git push -f origin fix/x", "allow"),
        ("git push --dry-run origin fix/x", "allow"),
        ("git push --force-with-lease=fix/x:abc123 origin fix/x", "allow"),
        ("git push origin HEAD:refs/heads/fix/x", "allow"),
        ("git push --no-delete origin fix/x", "allow"),
        ("git branch -d fix/x", "allow"),
        ("git branch -D fix/x", "allow"),
        ("git push origin main", "ask"),
        ("git push origin HEAD:dev", "ask"),
        ("git push origin dependabot/x", "deny"),
        ("git push origin --delete dependabot/x", "deny"),
        ("git push origin :renovate/x", "deny"),
        ("git push -d origin refs/heads/dependabot/x", "deny"),
    )

    def decide(self, command, agent=None, config=None):
        return policy.evaluate(command, {} if config is None else config, agent=agent)

    def test_each_delete_form_asks_for_every_caller(self):
        for agent in self.AGENTS:
            for command in self.DELETES:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, "ask")
                    self.assertIn(self.PHRASE, decision.reason)
                    self.assertIn("AGENTS.md: Human-in-the-Loop Gates", decision.reason)

    def test_forms_another_gate_asks_for_keep_that_reason(self):
        for agent in self.AGENTS:
            for command, phrase in self.OTHER_ASKS:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, "ask")
                    self.assertIn(phrase, decision.reason)

    def test_the_reviewer_is_denied_every_push(self):
        for command in self.DELETES + tuple(c for c, _ in self.OTHER_ASKS + self.UNCHANGED
                                            if c.startswith("git push")):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, "reviewer").action, "deny")

    def test_other_pushes_keep_their_decision(self):
        for agent in self.AGENTS:
            for command, expected in self.UNCHANGED:
                with self.subTest(agent=agent, command=command):
                    self.assertEqual(self.decide(command, agent).action, expected)

    def test_with_the_bot_rule_off_a_bot_branch_delete_asks(self):
        config = {"bot_branch_prefixes": []}
        for command in ("git push origin --delete dependabot/x", "git push origin :renovate/x"):
            with self.subTest(command=command):
                decision = self.decide(command, config=config)
                self.assertEqual(decision.action, "ask")
                self.assertIn(self.PHRASE, decision.reason)


class AgentsCleanRemoteDeleteTest(unittest.TestCase):
    """`scripts/agents_clean.py --remote --delete` deletes remote ticket heads from its own
    process, where the push rules cannot see it (#1317): the main session is asked, so the
    prompt is the maintainer's approval for that batch, and every subagent is denied. No
    spelling of the script, order of its options, abbreviation of `--delete` (argparse takes
    any unique prefix), wrapper, or chain hides it."""

    AGENTS = ("implementer", "integrator", "reviewer", "lead-helper")
    PHRASE = "agents_clean.py --remote --delete"
    DELETES = (
        "python3 scripts/agents_clean.py --remote --delete",
        "python3 scripts/agents_clean.py --remote --delete --sprint 1247",
        "python3 scripts/agents_clean.py --remote --sprint 1247 --delete",
        "python3 scripts/agents_clean.py --sprint 1247 --remote --delete",
        "python3 scripts/agents_clean.py --sprint 1247 --delete --remote",
        "python3 scripts/agents_clean.py --delete --remote",
        "python3 scripts/agents_clean.py --remote --sprint=1247 --delete",
        "python3 scripts/agents_clean.py --remote --del",
        "python3 scripts/agents_clean.py --remote --d",
        "python3 scripts/agents_clean.py --rem --dele",
        "python3 scripts/agents_clean.py --remote '--delete'",
        "python3 scripts/agents_clean.py --remote \"--delete\"",
        "python3 scripts/agents_clean.py --remote --delete=",
        "scripts/agents_clean.py --remote --delete",
        "./scripts/agents_clean.py --remote --delete --sprint 1247",
        "/home/u/r/scripts/agents_clean.py --remote --delete",
        "python3 /home/u/r/scripts/agents_clean.py --remote --delete",
        "python3 scripts//agents_clean.py --remote --delete",
        "python3 ./scripts/../scripts/agents_clean.py --remote --delete",
        "python3 Scripts/Agents_Clean.py --remote --delete",
        "python scripts/agents_clean.py --remote --delete",
        "python3.12 scripts/agents_clean.py --remote --delete",
        "/usr/bin/python3 scripts/agents_clean.py --remote --delete",
        "python3 -u scripts/agents_clean.py --remote --delete",
        "python3 -I -B scripts/agents_clean.py --remote --delete",
        "python3 -m scripts.agents_clean --remote --delete",
        "python3 -mscripts.agents_clean --remote --delete",
        "env python3 scripts/agents_clean.py --remote --delete",
        "env GH_TOKEN=x python3 scripts/agents_clean.py --remote --delete",
        "GH_TOKEN=x python3 scripts/agents_clean.py --remote --delete",
        "sudo python3 scripts/agents_clean.py --remote --delete",
        "nice python3 scripts/agents_clean.py --remote --delete",
        "timeout 600 python3 scripts/agents_clean.py --remote --delete",
        "time python3 scripts/agents_clean.py --remote --delete",
        "bash -c 'python3 scripts/agents_clean.py --remote --delete'",
        "sh -c \"python3 scripts/agents_clean.py --remote --sprint 1247 --delete\"",
        "cd /home/u/r && python3 scripts/agents_clean.py --remote --delete",
        "git -C /home/u/r fetch origin && python3 scripts/agents_clean.py --remote --delete",
        "python3 scripts/agents_clean.py --remote; python3 scripts/agents_clean.py --remote "
        "--delete",
        "python3 scripts/agents_clean.py --remote --delete 2>&1 | tee /tmp/out.txt",
        "python3 scripts/agents_clean.py --remote --delete > /tmp/out.txt",
        # A word the policy cannot read may expand to --delete.
        "python3 scripts/agents_clean.py --remote $(printf -- --delete)",
        "python3 scripts/agents_clean.py --remote \"$OPTION\"",
        "python3 scripts/agents_clean.py --remote ${OPTION}",
        "python3 scripts/agents_clean.py --remote `echo --delete`",
    )
    # Every other run of the script, and text that only names it, keeps its decision.
    UNCHANGED = (
        "python3 scripts/agents_clean.py",
        "python3 scripts/agents_clean.py --remote",
        "python3 scripts/agents_clean.py --remote --sprint 1247",
        "python3 scripts/agents_clean.py --check",
        "python3 scripts/agents_clean.py --apply",
        "python3 -m unittest .agents/policy/tests/test_agents_clean.py",
        "git log --format=%s -- scripts/agents_clean.py",
        "git commit -m 'fix(scripts): add agents_clean.py --remote --delete'",
        "grep -n -- --delete scripts/agents_clean.py",
        "python3 scripts/other_agents_clean.py --remote --delete",
    )
    # A runner that adds words at run time may add `--delete` (review of #1474): `xargs`
    # appends what it reads, `xargs -I`/`-i`/`--replace` and `find -exec`/`-execdir` fill in a
    # placeholder, so each fails closed whatever the input, which the policy cannot read.
    RUN_TIME_DELETES = (
        "printf '%s\\n' --delete | xargs python3 scripts/agents_clean.py --remote",
        "xargs python3 scripts/agents_clean.py --remote",
        "xargs -n 1 python3 scripts/agents_clean.py --remote",
        "xargs -L 1 python3 scripts/agents_clean.py --remote --sprint 1247",
        "xargs -0 -r scripts/agents_clean.py --remote",
        "xargs -a /tmp/opts python3 scripts/agents_clean.py --remote",
        "xargs env python3 scripts/agents_clean.py --remote",
        "xargs -I{} python3 scripts/agents_clean.py --remote {}",
        "xargs -I {} python3 scripts/agents_clean.py --remote {}",
        "xargs -I OPT python3 scripts/agents_clean.py --remote OPT",
        "xargs -i python3 scripts/agents_clean.py {} --remote",
        "xargs --replace=@ python3 -m scripts.agents_clean --remote @",
        "find /tmp/opts -type f -exec python3 scripts/agents_clean.py --remote {} \\;",
        "find /tmp/opts -execdir python3 scripts/agents_clean.py --remote {} +",
        "echo --delete | sudo xargs python3 scripts/agents_clean.py --remote",
        "bash -c 'xargs python3 scripts/agents_clean.py --remote'",
        "xargs bash -c 'python3 scripts/agents_clean.py --remote \"$@\"' _",
        "parallel python3 scripts/agents_clean.py --remote {} ::: --delete",
        "parallel python3 scripts/agents_clean.py --remote ::: --delete",
    )
    # Where nothing reaches the script at run time, its decision stays: a placeholder its
    # words do not hold, or a runner that runs another command.
    RUN_TIME_UNCHANGED = (
        "xargs -I{} python3 scripts/agents_clean.py --remote",
        "find /tmp -name x -exec python3 scripts/agents_clean.py --remote \\;",
        "xargs python3 scripts/other.py --remote",
        "find scripts -name '*.py' -exec grep -n -- --delete {} +",
    )
    # A script word the policy cannot read may be the script (second review of #1474), as
    # for agent_records.py --record-stop (#1131): a glob, a word a runner fills in, or an
    # expansion, given `--delete`; and every other route to it: `uv run`, `python -m runpy`,
    # the script on stdin, python code that names it, and a copy under another name.
    UNREAD_SCRIPT_DELETES = (
        "python3 scripts/agents_clea?.py --remote --delete",
        "python3 scripts/agents_clean.p[y] --remote --delete",
        "python3 scripts/*_clean.py --remote --delete",
        "scripts/agents_clea?.py --remote --delete",
        "printf '%s\\n' scripts/agents_clean.py | xargs -I{} python3 {} --remote --delete",
        "xargs -I S python3 S --remote --delete",
        "find scripts -name agents_clean.py -exec python3 {} --remote --delete \\;",
        "python3 $S --remote --delete",
        "python3 \"$S\" --remote --dele",
        "$S --remote --delete",
        "python3 $(echo scripts/agents_clean.py) --remote --delete",
        "uv run scripts/agents_clean.py --remote --delete",
        "uv run python3 scripts/agents_clean.py --remote --delete",
        "uv run -m scripts.agents_clean --remote --delete",
        "uv run --module=scripts.agents_clean --remote --delete",
        "python3 -m runpy scripts.agents_clean --remote --delete",
        "python3 - --remote --delete < scripts/agents_clean.py",
        "python3 < scripts/agents_clean.py - --remote --delete",
        "python3 -c 'import scripts.agents_clean as a; a.main()'",
        "python3 - <<'EOF'\nimport scripts.agents_clean\nEOF",
        "cp scripts/agents_clean.py /tmp/janitor.py",
        "ln -s scripts/agents_clean.py /tmp/janitor.py",
        "cat scripts/agents_clean.py > /tmp/janitor.py",
    )
    # Only where the script is what runs (the program or python's script, module, or code):
    # a search or a listing that names it, or a run of it without --delete, is no delete.
    NAMED_ONLY = (
        "find scripts -name '*.py' -exec grep -n agents_clean {} +",
        "find scripts -exec grep -n agents_clean {} \\;",
        "git ls-files | xargs grep -n agents_clean",
        "xargs grep -n agents_clean",
        "grep -rn agents_clean scripts",
        "grep -n agents_clean scripts/agents_clean.py",
        "python3 -m unittest discover -s .agents/policy/tests -p test_agents_clean.py",
        "python3 scripts/agents_clea?.py --remote",
        "python3 $S --remote --sprint 1247",
        "find scripts -name agents_clean.py -exec python3 {} --remote \\;",
        "uv run scripts/agents_clean.py --remote",
        "python3 - --remote < scripts/agents_clean.py",
        "cp scripts/agents_clean.py /tmp/",
        "cat scripts/agents_clean.py",
    )

    def test_an_unread_script_fails_closed(self):
        for agent in (None,) + self.AGENTS:
            for command in self.UNREAD_SCRIPT_DELETES:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, "ask" if agent is None else "deny")
                    if agent != "reviewer":  # the read-only allowlist may speak first
                        self.assertIn(self.PHRASE, decision.reason)

    def test_a_command_that_only_names_the_script_is_allowed(self):
        for agent in (None, "implementer", "integrator"):
            for command in self.NAMED_ONLY:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertNotIn(self.PHRASE, decision.reason or "")
                    self.assertEqual(decision.action, "allow", decision.reason)

    def decide(self, command, agent=None):
        return policy.evaluate(command, {}, agent=agent)

    def test_the_main_session_is_asked(self):
        for command in self.DELETES:
            with self.subTest(command=command):
                decision = self.decide(command)
                self.assertEqual(decision.action, "ask")
                self.assertIn(self.PHRASE, decision.reason)
                self.assertIn("AGENTS.md: Human-in-the-Loop Gates", decision.reason)

    def test_every_subagent_is_denied(self):
        for agent in self.AGENTS:
            for command in self.DELETES:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":  # the read-only allowlist may speak first
                        self.assertIn(self.PHRASE, decision.reason)

    def test_other_runs_and_mentions_keep_their_decision(self):
        for agent in (None, "implementer"):
            for command in self.UNCHANGED:
                with self.subTest(agent=agent, command=command):
                    self.assertNotIn(self.PHRASE, self.decide(command, agent).reason or "")

    def test_run_time_words_fail_closed(self):
        for agent in (None,) + self.AGENTS:
            for command in self.RUN_TIME_DELETES:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, "ask" if agent is None else "deny")
                    if agent != "reviewer":  # the read-only allowlist may speak first
                        self.assertIn(self.PHRASE, decision.reason)

    def test_an_unknown_runner_option_is_denied_to_everyone(self):
        """BSD `xargs -J` is no option GNU xargs has, so the policy cannot read the command
        it runs and denies it to the main session too (template ADR 0013)."""
        for agent in (None, "implementer"):
            with self.subTest(agent=agent):
                decision = self.decide(
                    "xargs -J % python3 scripts/agents_clean.py --remote %", agent)
                self.assertEqual(decision.action, "deny")
                self.assertIn("xargs -J", decision.reason)

    def test_runners_that_add_nothing_keep_their_decision(self):
        for agent in (None, "implementer"):
            for command in self.RUN_TIME_UNCHANGED:
                with self.subTest(agent=agent, command=command):
                    self.assertNotIn(self.PHRASE, self.decide(command, agent).reason or "")

    def test_the_printed_leased_delete_asks(self):
        """Both printed orders of the leased delete are a remote ref delete
        (template ADR 0046): the one `agents_clean.py --remote` prints for each head, the lease before
        `origin`, and the one `agent_merge.py` prints under `remote_cleanup: per_pr`, the
        lease after it (#1509 AC3). Each is asked, never denied, for the main session."""
        lease = "--force-with-lease=refs/heads/fix/ticket-1.1-x:" + "a" * 40
        commands = {"agents_clean.py": f"git push {lease} origin --delete fix/ticket-1.1-x",
                    "agent_merge.py": f"git push origin {lease} --delete fix/ticket-1.1-x"}
        for printer, command in commands.items():
            for agent in (None, "implementer", "integrator"):
                with self.subTest(printer=printer, agent=agent):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, "ask")
                    self.assertIn("Deleting a remote ref", decision.reason)

    def test_the_prefix_forms_are_mirrored_in_permissions_ask(self):
        """The forms of the gate a prefix can express are in `.claude/settings.json`'s
        permissions.ask, the fallback when the hook cannot run (template ADR 0046); the
        policy, the authority, judges every other order and spelling."""
        settings = Path(__file__).resolve().parents[3] / ".claude" / "settings.json"
        ask = json.loads(settings.read_text())["permissions"]["ask"]
        for form in ("python3 scripts/agents_clean.py --remote --delete",
                     "scripts/agents_clean.py --remote --delete"):
            with self.subTest(form=form):
                self.assertIn(f"Bash({form}:*)", ask)
                self.assertEqual(self.decide(form + " --sprint 1").action, "ask")


class GateTextCheckTest(unittest.TestCase):
    """A line that cannot run a gated script (agent_records.py --record-stop, agents_clean.py
    --remote --delete) is cleared by a cheap text check before _runs_gated_script reads each
    of its commands in full (#1475): the line, its quotes, escapes, and line continuations
    removed, names neither the script nor its module in any case, nor a prefix of the gated
    option, holds no word the policy cannot read (a glob, an expansion, a brace, find's
    `{}`), and no runner adds words to it at run time (`xargs`, `parallel`). Every line the
    check cannot clear takes the full reading as before, so no judgement changes. The same
    holds for the local-merge reread (_hidden_merge), which a line with no `merge` and no
    expansion cannot trip."""

    GATES = {"record-stop": policy._RECORD_STOP_GATE, "janitor": policy._JANITOR_GATE}
    AGENTS = (None, "implementer", "reviewer")
    # Lines the check clears for both gates.
    CLEARED = (
        "g" + "it status",
        "flock /tmp/l " * 3 + "g" + "it push origin main",
        ("g" + "it bisect run ") * 3 + "g" + "it status",
        "eval eval ls -la /tmp",
        "python3 scripts/pr_checks.py --local origin/x --title fix",
        "python3 -m unittest discover -s tests",
        "cat README.md > /tmp/r.md",
        "dock" + "er rm -f x",
    )
    # Lines the check cannot clear for the gate named, with what keeps them: each takes the
    # full reading.
    UNCLEARED = (
        ("record-stop", "the script", "python3 scripts/agent_records.py --sprint 1"),
        ("record-stop", "the module", "python3 -m scripts.agent_records --sprint 1"),
        ("record-stop", "another case", "python3 scripts/AGENT_Records.PY --sprint 1"),
        ("record-stop", "a case fold", "python3 scripts/agent_recordſ.py --sprint 1"),
        ("record-stop", "quotes in the name", "python3 scripts/agent_rec''ords.py --sprint 1"),
        ("record-stop", "an escape in the name", "python3 scripts/agent\\_records.py"),
        ("record-stop", "a line continuation", "python3 scripts/agent_rec\\\nords.py"),
        ("record-stop", "a heredoc", "python3 - <<'EOF'\nimport agent_records\nEOF"),
        ("record-stop", "a here-string", "python3 - <<< 'import agent_records'"),
        ("record-stop", "a copy", "cp scripts/agent_records.py /tmp/r.py"),
        ("record-stop", "the option alone", "python3 -c pass --record-stop a1"),
        ("record-stop", "an option prefix", "python3 - --rec a1"),
        ("record-stop", "a quoted option", "python3 - -'-'rec a1"),
        ("record-stop", "a glob", "python3 scripts/agent_rec*.py"),
        ("record-stop", "an expansion", "python3 $S"),
        ("record-stop", "xargs", "ls | xargs python3"),
        ("janitor", "the script", "python3 scripts/agents_clean.py --remote"),
        ("janitor", "another case", "python3 Scripts/AGENTS_CLEAN.py --remote"),
        ("janitor", "a copy", "ln -s scripts/agents_clean.py /tmp/j.py"),
        ("janitor", "the option alone", "python3 -c pass --remote --delete"),
        ("janitor", "an option prefix", "python3 - --remote --d"),
        ("janitor", "a glob", "python3 scripts/?????_clean.py --remote"),
        ("janitor", "a bracket glob", "python3 scripts/agents_clea[n].py --remote"),
        ("janitor", "a brace", "python3 scripts/agents_{clean,x}.py --remote"),
        ("janitor", "an expansion", "python3 \"$S\" --remote"),
        ("janitor", "a substitution", "python3 `cat f` --remote"),
        ("janitor", "find's {}", "find scripts -exec python3 {} --remote \\;"),
        ("janitor", "xargs", "ls | xargs python3"),
        ("janitor", "parallel", "parallel python3 ::: a"),
    )
    # Lines that may hide a local merge, and lines that cannot.
    MERGES = ("g" + "it $X merge", "g" + "it ${X}merge", "g" + "it -C {a,b} merge",
              "g" + "it \"$X\" merge", "g" + "it `echo` merge", "g" + "it merge dev",
              "g" + "it -C a* merge")
    NO_MERGES = ("g" + "it status", ("g" + "it bisect run ") * 3 + "g" + "it status",
                 "flock /tmp/l " * 3 + "g" + "it push origin main")

    def corpus(self):
        lines = list(self.CLEARED) + [line for _, _, line in self.UNCLEARED]
        lines += list(self.MERGES) + list(self.NO_MERGES)
        lines += list(SubagentRecordStopTest.STOPS) + list(SubagentRecordStopRoutesTest.ROUTES)
        lines += list(SubagentRecordStopRoutesTest.ALLOWED)
        clean = AgentsCleanRemoteDeleteTest
        for group in (clean.DELETES, clean.UNCHANGED, clean.RUN_TIME_DELETES,
                      clean.RUN_TIME_UNCHANGED, clean.UNREAD_SCRIPT_DELETES, clean.NAMED_ONLY):
            lines += list(group)
        return lines

    def test_the_check_clears_a_line_that_cannot_run_a_gated_script(self):
        for line in self.CLEARED:
            for name, gate in self.GATES.items():
                with self.subTest(line=line, gate=name):
                    self.assertTrue(policy._gate_unnamed(line, gate))

    def test_the_check_clears_no_line_that_may_run_one(self):
        for name, what, line in self.UNCLEARED:
            with self.subTest(gate=name, case=what):
                self.assertFalse(policy._gate_unnamed(line, self.GATES[name]))

    def test_a_cleared_line_takes_no_full_reading(self):
        for line in self.CLEARED:
            for agent in self.AGENTS:
                with self.subTest(line=line, agent=agent), mock.patch.object(
                        policy, "_runs_gated_script",
                        wraps=policy._runs_gated_script) as full:
                    policy.evaluate(line, {}, agent=agent)
                    full.assert_not_called()

    def test_a_line_the_check_cannot_clear_takes_the_full_reading(self):
        # The record-stop gate judges subagents only; the janitor gate every session.
        for name, what, line in self.UNCLEARED:
            for agent in (None, "implementer") if name == "janitor" else ("implementer",):
                with self.subTest(gate=name, case=what, agent=agent), mock.patch.object(
                        policy, "_runs_gated_script",
                        wraps=policy._runs_gated_script) as full:
                    policy.evaluate(line, {}, agent=agent)
                    gates = [call.args[1] for call in full.call_args_list]
                    self.assertIn(self.GATES[name], gates)

    def test_a_named_script_is_still_judged_and_an_unnamed_line_is_not(self):
        stop = "python3 scripts/agent_records.py --record-stop a1"
        delete = "python3 scripts/agents_clean.py --remote --delete"
        self.assertEqual(policy.evaluate(stop, {}, agent="implementer").action, "deny")
        self.assertEqual(policy.evaluate(delete, {}).action, "ask")
        self.assertEqual(policy.evaluate(delete, {}, agent="implementer").action, "deny")
        self.assertEqual(policy.evaluate("python3 scripts/pr_checks.py --local x", {},
                                         agent="implementer").action, "allow")

    def test_every_judgement_stays_without_the_check(self):
        # The policy with the checks never clearing judges each line as the full reading does.
        lines = self.corpus()
        for agent in (None, "implementer"):
            for line in lines:
                with self.subTest(line=line, agent=agent):
                    cheap = policy.evaluate(line, {}, agent=agent)
                    with mock.patch.object(policy, "_gate_unnamed", return_value=False), \
                            mock.patch.object(policy, "_may_hide_merge", return_value=True):
                        full = policy.evaluate(line, {}, agent=agent)
                    self.assertEqual(cheap, full)

    def test_a_line_with_no_merge_and_no_expansion_is_not_read_again(self):
        for line in self.MERGES:
            with self.subTest(line=line):
                self.assertTrue(policy._may_hide_merge(line))
                self.assertNotEqual(policy.evaluate(line, {}).action, "allow")
        for line in self.NO_MERGES:
            with self.subTest(line=line), mock.patch.object(
                    policy, "_raw_words", wraps=policy._raw_words) as reread:
                self.assertFalse(policy._may_hide_merge(line))
                policy.evaluate(line, {})
                reread.assert_not_called()


class HttpPushTest(unittest.TestCase):
    """`git http-push`, a push over WebDAV, is judged as `git push` is (#462): its first
    positional word is the URL, then the refs, which take refspecs (`src:dst`)."""

    AGENTS = (None, "implementer")
    JUDGED = (
        ("git http-push https://example.com/r.git main", "ask", "Pushing to dev or main"),
        ("git http-push https://example.com/r.git HEAD:refs/heads/dev", "ask",
         "Pushing to dev or main"),
        ("git http-push --all https://example.com/r.git", "ask", "Pushing to dev or main"),
        ("git http-push https://example.com/r.git v1.2.3", "ask", "Pushing tags"),
        ("git http-push https://example.com/r.git", "ask", "does not name its destination"),
        ("git http-push https://example.com/r.git HEAD", "ask", "does not name its destination"),
        ("git -C /tmp/r http-push https://example.com/r.git main", "ask",
         "Pushing to dev or main"),
        ("git-http-push https://example.com/r.git main", "ask", "Pushing to dev or main"),
        ("git http-push https://example.com/r.git dependabot/x", "deny", "template ADR 0031"),
    )
    UNCHANGED = (
        ("git http-push https://example.com/r.git fix/x", "allow"),
        ("git http-push --dry-run https://example.com/r.git fix/x", "allow"),
        ("git http-push -h", "allow"),
    )

    def decide(self, command, agent=None):
        return policy.evaluate(command, {}, agent=agent)

    def test_each_form_is_judged_as_a_push(self):
        for agent in self.AGENTS:
            for command, action, phrase in self.JUDGED:
                with self.subTest(agent=agent, command=command):
                    decision = self.decide(command, agent)
                    self.assertEqual(decision.action, action)
                    self.assertIn(phrase, decision.reason)

    def test_other_forms_keep_their_decision(self):
        for agent in self.AGENTS:
            for command, expected in self.UNCHANGED:
                with self.subTest(agent=agent, command=command):
                    self.assertEqual(self.decide(command, agent).action, expected)

    def test_the_reviewer_is_denied_every_form(self):
        for command, _, _ in self.JUDGED:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, "reviewer").action, "deny")


class UpstreamValueOptionTest(unittest.TestCase):
    """A long option's separate value is not read as short flags (#462): the `t` inside
    `--sort -committerdate` is not `--track`, so the words after it are not upstreams."""

    def test_a_long_options_value_is_not_read_as_flags(self):
        for command in (
                "git branch --sort -committerdate --merged main",
                "git branch --sort=-committerdate --merged main",
                "git branch --sort -committerdate main",
                "git branch --format -t main",
                "git branch --contains -t main",
                "git branch --no-merged -t dev",
                "git switch --orphan -t main",
                "git checkout --conflict -t main"):
            with self.subTest(command=command):
                self.assertEqual(policy.evaluate(command, {}).action, "allow")

    def test_a_track_flag_after_the_value_still_counts(self):
        for command in (
                "git branch --sort -committerdate -t x origin/main",
                "git branch --sort x --track y origin/dev",
                "git branch -t x origin/main --sort -committerdate"):
            with self.subTest(command=command):
                decision = policy.evaluate(command, {})
                self.assertEqual(decision.action, "ask")
                self.assertIn("Pushing to dev or main", decision.reason)


class ConfigLoadingTest(unittest.TestCase):
    def test_missing_config_is_empty(self):
        self.assertEqual(policy.load_config(Path("/nonexistent/config.json")), {})

    def test_template_config_is_valid(self):
        config = policy.load_config()
        self.assertIsInstance(config, dict)
        self.assertNotIn("safe_recovery_prefixes", config)


class RequotedRoundTripTest(unittest.TestCase):
    """_requoted's text lexes back to exactly its words, with no unquoted brace (#382): the
    premise on which a requoted command skips _braces_overflow (#374)."""

    SEED = 382
    COUNT = 3000
    PIECES = [
        "'", '"', "$", "`", "{", "}", ",", "..", "\\", "\n", "\t", " ", ";", "|", "&", "<", ">",
        "(", ")", "*", "?", "[", "]", "~", "#", "=", "a", "Z", "0", "-", "/", "$(", "${", "{1..3}",
        "{a,b}", "{}", "e\u0301", "\u2028", "\u00e9", "\u4e2d", "\U0001f600", "\x00", "\x7f",
    ]

    @staticmethod
    def _texts(text):
        """The texts of the words the policy's lexer makes of `text` (None when it fails)."""
        lexed = policy._lex(text)
        return None if lexed is None else [word[0] for word in lexed]

    @staticmethod
    def _unquoted_braces(text):
        """The braces of `text` outside every quote, scanned as bash reads quotes."""
        found, quote, i = [], None, 0
        while i < len(text):
            c = text[i]
            if quote == "'":
                quote = None if c == "'" else quote
            elif quote == '"':
                if c == "\\":
                    i += 1
                elif c == '"':
                    quote = None
            elif c == "\\":
                i += 1
            elif c in "'\"":
                quote = c
            elif c in "{}":
                found.append(i)
            i += 1
        return found

    def test_random_words_round_trip(self):
        rng = random.Random(self.SEED)
        for index in range(self.COUNT):
            words = ["".join(rng.choices(self.PIECES, k=rng.randint(0, 6)))
                     for _ in range(rng.randint(1, 5))]
            text = policy._requoted(words)
            context = f"seed {self.SEED} index {index}: words {words!r}, text {text!r}"
            self.assertEqual(self._texts(text), words, context)
            self.assertEqual(self._unquoted_braces(text), [], context)
            self.assertFalse(policy._braces_overflow(text), context)

    def test_both_quoting_paths_are_exercised(self):
        self.assertEqual(policy._requoted(["a$b"]), '"a$b"')
        self.assertEqual(policy._requoted(["a b"]), shlex.quote("a b"))
        self.assertEqual(self._texts(policy._requoted(["{a,b}", "$x", "`y`"])),
                         ["{a,b}", "$x", "`y`"])


class ReviewerVerdictApostropheTest(unittest.TestCase):
    """The verdict-file printf with an apostrophe in a line (#426)."""

    def decide(self, command):
        return policy.evaluate(command, {}, agent="reviewer").action

    def test_an_escaped_apostrophe_is_allowed(self):
        cmd = ("printf '%s\\n' 'the maintainer'\\''s step' 'REVIEW-VERDICT: APPROVE' "
               "> /tmp/review-1-abc")
        self.assertEqual(self.decide(cmd), "allow")

    def test_an_unescaped_apostrophe_followed_by_shell_text_is_denied(self):
        cmd = "printf '%s\\n' 'the maintainer's step; rm -rf x' > /tmp/review-1-abc"
        self.assertEqual(self.decide(cmd), "deny")

    def test_a_backtick_span_in_a_quoted_argument_is_allowed(self):
        cmd = "printf '%s\\n' 'run `make test` first' 'REVIEW-VERDICT: APPROVE' > /tmp/review-1-abc"
        self.assertEqual(self.decide(cmd), "allow")


class ProtectedPathLinkWriteTest(unittest.TestCase):
    """Shell writes into the main checkout's `.agents/policy/` and into any `.agents/state/`
    stay denied, also when a link, a checkout, or a directory change made earlier on the line
    leads the write there (#1204; regression guards for the scratch exemption of #1260, from
    the three Reviewer rounds of PR #1259)."""

    AGENTS = ("implementer", "integrator", "general-purpose")
    DIRECTORIES = {
        ".agents/policy": "the main checkout's .agents/policy/",
        ".agents/state": ".agents/state/",
    }

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.main = self.tmp / "repo"
        (self.main / ".agents" / "policy").mkdir(parents=True)
        (self.main / ".agents" / "state").mkdir(parents=True)
        admin = self.main / ".git" / "worktrees" / "agent-x"
        admin.mkdir(parents=True)
        (admin / "commondir").write_text("../..\n")
        self.worktree = self.main / ".claude" / "worktrees" / "agent-x"
        self.worktree.mkdir(parents=True)
        (self.worktree / ".git").write_text(f"gitdir: {admin}\n")

    def decide(self, command, agent):
        return policy.evaluate(command, {}, agent=agent, cwd=str(self.worktree))

    def reason(self, directory):
        return policy._AGENT_PROTECTED_WRITE_REASON.format(self.DIRECTORIES[directory])

    def test_a_write_into_the_main_checkout_stays_denied(self):
        link = self.tmp / "link"
        link.symlink_to(self.main)
        for directory in self.DIRECTORIES:
            for cmd in (f"echo x > {self.main}/{directory}/f", f"echo x > ../../../{directory}/f",
                        f"cp a.py {self.main}/{directory}/f", f"echo x > {link}/{directory}/f",
                        f"echo x > {self.tmp}/re*/{directory}/f"):
                for agent in self.AGENTS:
                    with self.subTest(cmd=cmd, agent=agent):
                        decision = self.decide(cmd, agent)
                        self.assertEqual(decision.action, "deny")
                        self.assertEqual(decision.reason, self.reason(directory))

    def test_the_records_of_a_worktree_or_another_checkout_stay_denied(self):
        clone = self.tmp / "clone"
        (clone / ".git").mkdir(parents=True)
        for cmd in ("echo x > .agents/state/f", f"echo x > {self.worktree}/.agents/state/f",
                    f"echo x > {clone}/.agents/state/f", "echo x > /home/u/r/.agents/state/f",
                    "echo x > $TMPDIR/t/.agents/state/f", "echo x > ~/t/.agents/state/f"):
            for agent in self.AGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    decision = self.decide(cmd, agent)
                    self.assertEqual(decision.action, "deny")
                    self.assertEqual(decision.reason, self.reason(".agents/state"))

    def test_a_link_or_checkout_made_on_the_line_keeps_the_write_denied(self):
        # A path judged before the line runs may not be where the write lands: a link, a
        # moved link, or a checkout the same line makes may lead it into the main checkout or
        # a worktree (Reviewer rounds 1 to 3 of PR #1259, #1260).
        link = self.tmp / "zzl"
        holder = self.tmp / "q"
        checkout = self.tmp / "wt"
        makers = (f"ln -s {self.main} {link}", f"ln {self.main} {link}",
                  f"cp -s {self.main} {link}", f"cp -a {self.tmp}/old {link}",
                  f"mv {self.tmp}/old {link}", f"sudo ln -s {self.main} {link}",
                  f"bash -c 'ln -s {self.main} {link}'",
                  f"python3 -c 'import os; os.symlink(\"{self.main}\", \"{link}\")'",
                  f"mount --bind {self.main} {link}",
                  # A program name the shell unquotes, and any command that may make a link
                  # or a checkout, or run code the policy does not read.
                  f"l\"\"n -s {self.main} {link}", f"l\\n -s {self.main} {link}",
                  f"l''n -s {self.main} {link}",
                  f"python3 -m tarfile -e {self.tmp}/a.tar {link}",
                  f"cd {self.tmp} && git apply {self.tmp}/p.diff",
                  f"patch -p1 -d {self.tmp} < {self.tmp}/p.diff",
                  f"git -C {self.tmp} checkout -- zzl",
                  f"sh {self.tmp}/mk.sh", f"python3 {self.tmp}/mk.py",
                  f"bash {self.tmp}/mk.sh", f"{self.tmp}/mk.sh",
                  f"echo() {{ ln -s {self.main} {link}; }}",
                  f"PATH={self.tmp}/bin:$PATH echo x", "env echo x",
                  "for i in 1; do echo x; done", f"cp -r {self.tmp}/old {link}")
        lines = []
        for directory in self.DIRECTORIES:
            for make in makers:
                for write in (f"echo x > {link}/{directory}/f",
                              f"cp a.py {link}/{directory}/f"):
                    lines.append((directory, f"{make} && {write}"))
            lines.append((directory, f"git worktree add {checkout} && "
                                     f"echo x > {checkout}/{directory}/f"))
        lines.append((".agents/state", f"mkdir -p {holder} && ln -s {self.worktree} "
                                       f"{holder}/w && echo x > {holder}/w/.agents/state/f"))
        for directory, cmd in lines:
            for agent in self.AGENTS + ("reviewer",):
                with self.subTest(cmd=cmd, agent=agent):
                    decision = self.decide(cmd, agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertEqual(decision.reason, self.reason(directory))

    def test_a_directory_change_or_dotdot_after_a_link_keeps_the_write_denied(self):
        # `cd -`, a bare `pushd`, and `pushd +1` return to the main checkout, and `..` after
        # a link leaves the directory the link points into (Reviewer round 3 of PR #1259).
        # `..` into the main checkout's `.agents/policy/` through a link is left to #1260.
        away = self.tmp / "zq9"
        link = self.tmp / "zp" / "lnk"
        link.parent.mkdir()
        link.symlink_to(self.main / "scripts")
        lines = []
        for directory in self.DIRECTORIES:
            write = f"echo x > {directory}/f"
            lines += [(directory, f"cd {self.main} && cd {away} && cd - && {write}"),
                      (directory, f"pushd {self.main} && pushd {away} && pushd +1 && {write}")]
        lines += [(".agents/state", f"pushd {self.main} && pushd {away} && pushd && "
                                    "echo x > .agents/state/f"),
                  (".agents/state", f"echo x > {link}/../.agents/state/f"),
                  (".agents/state", f"cd -P {link}/.. && echo x > .agents/state/f")]
        for directory, cmd in lines:
            for agent in self.AGENTS + ("reviewer",):
                with self.subTest(cmd=cmd, agent=agent):
                    decision = self.decide(cmd, agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertEqual(decision.reason, self.reason(directory))


class GitDirWriteFalseDenyTest(unittest.TestCase):
    """The git-directory write rule's false denies of #997 (#1204, AC5): a destination built
    from a numeric `date` format is outside the git directory, so it is allowed, and so is
    python that only reads `.git`. The other shapes keep their denial, each for the reason
    recorded in KEPT; no write into the git directory becomes allowed."""

    ROLES = ("implementer", "integrator", "general-purpose")
    ALLOWED = (
        "echo x > \"/tmp/review-$(date +%s).md\"",
        "echo x > \"/tmp/review-$(date +%Y%m%d-%H%M%S).md\"",
        "echo x > \"/tmp/review-$(date -u +%s).md\"",
        "echo x > \"review-$(date +%s).md\"",
        "python3 -c \"print(open('.git/HEAD').read())\"",
    )
    KEPT = {
        # A branch name is text the repository chooses: after `.gi`, `t/hooks/pre-commit`
        # is a valid branch that spells a hook path.
        "branch": "echo x > \"/tmp/$(git branch --show-current).md\"",
        # `$PWD` is the directory the shell runs in: in the git directory, its basename is
        # `.git`.
        "basename": "echo x > \"/tmp/$(basename $PWD).md\"",
        # `$TMPDIR` is set by the environment, which an earlier line may have pointed at the
        # git directory, and the line names `.git`.
        "TMPDIR": "printf \".git/\\n\" >> \"$TMPDIR/x\"",
        # A link whose source expands may point into the git directory (`$PWD` there), so a
        # later write through the link lands in it.
        "ln": "ln -s \"$PWD/scripts\" /tmp/s",
        # A format with a letter or a `.` may print `.git`, as may one with a name.
        "date literal": "echo x > \"/tmp/x/$(date +.git%s)/hooks/pre-commit\"",
        "date name": "echo x > \"/tmp/x/$(date +%A).md\"",
        "date option": "echo x > \"/tmp/x/$(date -f /tmp/d +%s).md\"",
        # A numeric name in the git directory is still a write there.
        "date in .git": "cd .git/hooks && echo x > \"$(date +%s)\"",
        "date after .git": "echo x > \".git/hooks/$(date +%s)\"",
    }

    def test_a_numeric_date_destination_is_allowed(self):
        for cmd in self.ALLOWED:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "allow")

    # The kind of write each kept shape is denied as (#1286, #1321).
    KEPT_REASONS = {
        "branch": "destination", "basename": "destination", "TMPDIR": "destination",
        "ln": "link", "date literal": "destination", "date name": "destination",
        "date option": "destination", "date in .git": "hook", "date after .git": "hook",
    }

    # The word a kept destination could not be read for, which its reason names (#1860,
    # AC5): the destination as typed, a substitution shown as `$(...)`.
    KEPT_UNREAD = {
        "branch": "/tmp/$(...).md", "basename": "/tmp/$(...).md", "TMPDIR": "$TMPDIR/x",
        "date literal": "/tmp/x/$(...)/hooks/pre-commit", "date name": "/tmp/x/$(...).md",
        "date option": "/tmp/x/$(...).md",
    }

    def test_the_kept_shapes_stay_denied(self):
        self.assertEqual(set(self.KEPT_REASONS), set(self.KEPT))
        self.assertEqual(set(self.KEPT_UNREAD), {
            name for name, kind in self.KEPT_REASONS.items() if kind == "destination"})
        reasons = dict(GIT_DIR_WRITE_REASONS, hook=GIT_PROGRAM_WRITE_REASONS["hook"])
        for name, cmd in self.KEPT.items():
            for role in self.ROLES:
                with self.subTest(shape=name, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "deny")
                    expected = (unread_destination_reason(self.KEPT_UNREAD[name])
                                if name in self.KEPT_UNREAD
                                else reasons[self.KEPT_REASONS[name]])
                    self.assertEqual(decision.reason, expected)


class GitDirDataPatternTest(unittest.TestCase):
    """#1860, the template ADR 0070 amendment of 2026-12-25: the pattern characters of an
    inert `awk` program and of a `sed` script that runs, reads, and writes nothing are data
    to the git-directory rule, on a line whose every command is such a program or a text
    program typed in literal words. `.*` there is no glob that may match `.git`. Every
    other line keeps its decision: a literal name of the git directory, a write target, a
    program that is not inert, and a line that may run its data."""

    ROLES = ("implementer", "integrator", "general-purpose")
    # The two rows the amendment's table marks "allow (was deny, git-directory)", then the
    # same classes beside text programs.
    DATA = (
        "awk '/^Ran .*/ {print}' /tmp/out.txt",
        "sed -i '1s/.*/x/' /tmp/x.txt && awk '{print length}' /tmp/x.txt",
        "cat /tmp/out.txt | awk '/^Ran .*/ {print}'",
        "awk '/^Ran .*/ {print}' /tmp/out.txt | head -3",
        "grep -c Ran /tmp/out.txt; awk -F: '/^Ran .*/ {print $1}' /tmp/out.txt",
        "sed -n -e '1s/.*/x/p' /tmp/x.txt | head -3; awk '{print length}' /tmp/x.txt",
    )
    # The amendment's "deny (kept)" rows for this rule.
    KEPT_ROWS = (
        "sed -i 's/a/b/' .git/config",
        "cat x > .git/config",
        "echo x | tee .git/hooks/pre-commit",
        "python3 -c 'open(\".git/config\", \"a\").write(\"x\")'",
        "awk '{print > \".git/config\"}' x.txt",
        "echo 'cp /tmp/h .git/config' | sh",
        "printf '%s\\n' .git/hooks/pre-commit | xargs cp /tmp/h",
        "awk '/^Ran .*/ {print}' /tmp/out.txt | sh",
        "ln -s .git /tmp/g",
        "python3 -c 'import shutil; shutil.copy(\"/tmp/h\", \".git/hooks/pre-commit\")'",
        "sed -i '1e cp /tmp/h ./.gi?/hooks/pre-commit' docs/x.md",
        "sed -i '1,5w .gi?/hooks/pre-commit' docs/x.md",
        "awk 'BEGIN{system(\"cp /tmp/h .gi?/config\")}'",
        "python3 -c 'import os; os.system(\"cp /tmp/h .gi?/config\")'",
        "python3 -c 'print(\".gi\" + \"t/config\")'",
        "awk '{print $1}' /r/.git/config",
        "sed -i 's/.*/x/' .gi?/config",
    )
    # The neighbours of the two rows: the same data on a line that may run it, in a program
    # the base's test does not accept as inert, or beside a word the rule still reads.
    KEPT_NEIGHBOURS = (
        # The output of the program goes to a file, a shell, or a runner.
        "awk '/^Ran .*/ {print}' /tmp/out.txt > /tmp/r.sh",
        "awk '/^Ran .*/ {print}' /tmp/out.txt | xargs cp /tmp/h",
        "awk '/^Ran .*/ {print}' /tmp/out.txt | tee /tmp/r.sh",
        "sed -n '1s/.*/x/p' /tmp/x.txt | sh; awk '{print length}' /tmp/x.txt",
        # Another command of the line is no text program: it may read the line's own text.
        "awk '/^Ran .*/ {print}' /tmp/out.txt; sh /tmp/r.sh",
        "awk '/^Ran .*/ {print}' /tmp/out.txt; python3 /tmp/x.py",
        "awk '/^Ran .*/ {print}' /tmp/out.txt; bash -c 'true'",
        "awk '/^Ran .*/ {print}' /tmp/out.txt && cp /tmp/h /tmp/k",
        "git log --oneline | awk '/^Ran .*/ {print}'",
        "trap 'eval \"${BASH_COMMAND#awk }\"' DEBUG; awk 'cp /tmp/h .g*/config' x",
        "awk 'cp /tmp/h .g*/config' x; eval \"$_\"",
        "( awk '/^Ran .*/ {print}' /tmp/out.txt )",
        "x=$(awk '/^Ran .*/ {print}' /tmp/out.txt)",
        "awk '/^Ran .*/' /tmp/x; git commit -m x",
        "awk '/^Ran .*/' /tmp/x | git commit -F -",
        "awk '/^Ran .*/' /tmp/x; . /tmp/r.sh",
        "awk '/^Ran .*/' /tmp/x\nsh /tmp/r.sh",
        "alias awk=cp; awk '.g*/config' /tmp/x",
        "sed -i 's/.*/x/' /tmp/x.sh; awk '{print}' /tmp/x; sh /tmp/x.sh",
        "sed 's/.*/cp \\/tmp\\/h .g*\\/config/' /tmp/x | sh; awk '{print}' /tmp/x",
        "sed 's/.*/x/' /tmp/x > /tmp/r.sh; awk '{print}' /tmp/x",
        # A keyword, a wrapper, or input the shell feeds stands beside the program.
        "while true; do awk '/^Ran .*/' /tmp/x; done",
        "time awk '/^Ran .*/' /tmp/x",
        "exec awk '/^Ran .*/' /tmp/x",
        "coproc awk '/^Ran .*/' /tmp/x",
        "awk '/^Ran .*/' /tmp/x &",
        "awk '/^Ran .*/' /tmp/x <<< 'x'",
        "awk '/^Ran .*/' <<'EOF'\nx\nEOF",
        "awk -F '.g*' '{print}' /tmp/x",
        "awk '{print}' 'x=.g*'",
        # The program is not the bare awk or sed the line types, or it loads another one.
        "env awk '/^Ran .*/ {print}' /tmp/out.txt",
        "/tmp/awk '/^Ran .*/ {print}' /tmp/out.txt",
        "PATH=/tmp/x:$PATH awk '/^Ran .*/ {print}' /tmp/out.txt",
        "awk -f /tmp/p.awk '/^Ran .*/ {print}' /tmp/out.txt",
        "awk -v 'x=.*' '{print x}' /tmp/out.txt",
        "sed -e '1s/.*/x/' -f /tmp/s.sed /tmp/x.txt && awk '{print length}' /tmp/x.txt",
        "sed -i.bak '1s/.*/x/' /tmp/x.txt && awk '{print length}' /tmp/x.txt",
        # The text is not one single-quoted literal, so the shell reads it.
        "sed -i \"1s/.*/x/\" /tmp/x.txt && awk '{print length}' /tmp/x.txt",
        "awk \"/^Ran .*/ {print}\" /tmp/out.txt",
        "awk '/^Ran .*/ {print}' \"$F\"",
        # A program the base's test does not accept as inert keeps the glob reading. Row 5
        # of the ticket, pinned here as kept by the first slice, is allowed by a class
        # added to the amendment: `GitDirShellWordsTest.TEST_RUN_SUMMARIES`.
        "awk '/^Ran .*/ {print | \"sh\"}' /tmp/out.txt",
        "awk '/^Ran .*/ {system(\"cp /tmp/h /tmp/k\")}' /tmp/out.txt",
        "sed -i '1s/.*/x/;1e cp /tmp/h .g*/config' /tmp/x.txt "
        "&& awk '{print length}' /tmp/x.txt",
        "sed -i '1s/.*/x/w /tmp/r.sh' /tmp/x.txt && awk '{print length}' /tmp/x.txt",
        # Row 6 of the ticket, a pattern argument of `grep`, was pinned here as kept by
        # the first slice; the amendment's table now marks it:
        # `GitDirShellWordsTest.GREP_PATTERNS`.
        # A configuration file of the git directory beside the data, and a glob in a word
        # that is not the program's text. Rows 3 and 8 of the ticket, pinned here as kept
        # by the first slice, are allowed by the classes added to the amendment:
        # `GitDirShellWordsTest.AWK_READS`.
        "awk '/^Ran .*/ {print}' /r/.git/config",
        "awk '/^Ran .*/ {print}' .gi?/config",
        "awk '/^Ran .*/ {print}' '.gi?'",
        "sed -i '1s/.*/x/' /tmp/x.txt && awk '{print length}' .gi?/config",
        "sed -i '1s/.*/x/' '.g*' && awk '{print length}' /tmp/x.txt",
        "cat '.g*' | awk '/^Ran .*/ {print}'",
    )

    def test_a_pattern_of_an_inert_program_is_no_glob_of_the_git_directory(self):
        for cmd in self.DATA:
            with self.subTest(cmd=cmd):
                self.assertIsNone(policy._launch_git_dir_writes(cmd))
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "allow")

    def test_the_kept_rows_of_the_amendment_stay_denied(self):
        for cmd in self.KEPT_ROWS:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")

    def test_a_line_that_may_run_or_write_its_data_stays_denied(self):
        for cmd in self.KEPT_NEIGHBOURS:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")

    def test_the_reason_names_the_word_the_rule_read_not_the_data(self):
        glob = ", a glob that may match `.git`"
        for cmd, word in (("awk '/^Ran .*/ {print}' '.gi?'", ".gi?"),
                          ("cat '.g*' | awk '/^Ran .*/ {print}'", ".g*")):
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_git_dir_writes(cmd), "code")
                self.assertEqual(policy._launch_git_dir_code_word(cmd), (word, glob))
                reason = policy.evaluate(cmd, {}, agent="implementer").reason
                self.assertIn("(the word `" + word + "`" + glob + ")", reason)
        # A line the data rule does not cover keeps the word it named before.
        for cmd in ("awk '/^Ran .*/ {print}' /tmp/out.txt | sh",
                    "awk '/^Ran .*/ {print}' /tmp/out.txt; python3 /tmp/x.py"):
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_git_dir_code_word(cmd), (".*", glob))

    def test_the_main_session_keeps_its_decisions(self):
        for cmd in self.DATA + self.KEPT_NEIGHBOURS:
            with self.subTest(cmd=cmd):
                self.assertNotIn("git directory through", policy.evaluate(cmd, {}).reason or "")


class GitDirShellWordsTest(unittest.TestCase):
    """#1860, the classes ticket 104.2 added to the template ADR 0070 amendment (#1758,
    #1773): the git-directory rule judges the words a line can write through, so a read,
    a pattern, and a directory held in a variable are allowed, and each write beside them
    keeps its deny. Lines are only classified, never run."""

    ROLES = ("implementer", "integrator", "general-purpose")

    def assert_allowed(self, lines):
        for cmd in lines:
            with self.subTest(cmd=cmd):
                self.assertIsNone(policy._launch_git_dir_writes(cmd))
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "allow")

    def assert_denied(self, lines):
        for cmd in lines:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")

    # AC1, row 1 of the ticket: a `sed` that only prints writes no file, so the `w` of a
    # file operand (`.git/worktrees`) is no `w` command.
    SED_PRINTS = (
        "sed -n 1p .git/worktrees/x/gitdir",
        "sed -n '1p' .git/worktrees/x/commondir",
        "sed -n -e 1p -e 2p .git/worktrees/agent-1/HEAD",
        "sed -n 1,3p /r/.git/worktrees/x/gitdir | head -2",
        "sed -E -n 's/^gitdir: //p' .git/worktrees/x/gitdir",
        "cat .git/HEAD; sed -n 1p .git/worktrees/x/gitdir",
        # Each spelling of an inert script and of an option that writes and runs nothing,
        # all before the first file operand.
        "sed -n --expression 1p .git/worktrees/x/gitdir",
        "sed -n --expression=1p .git/worktrees/x/gitdir",
        "sed --expression=1p -n .git/worktrees/x/gitdir",
        "sed -n -- 1p .git/worktrees/x/gitdir",
        "sed -nE '/^gitdir/p' .git/worktrees/x/gitdir",
        "sed -n -r -s -u -z 1p .git/worktrees/x/gitdir",
        "sed --quiet --regexp-extended '1p;2p' .git/worktrees/x/gitdir",
        "sed -n '1p\n2p' .git/worktrees/x/gitdir",
        "sed -n '1p' .git/worktrees/x/gitdir .git/worktrees/y/gitdir",
    )
    # The same `sed` with a write, or one the policy cannot read as the bare program: each
    # keeps kind "destination".
    SED_WRITES = (
        "sed -n -i 1p .git/worktrees/x/gitdir",
        "sed -i 1p .git/worktrees/x/gitdir",
        "sed --in-place -n 1p .git/worktrees/x/gitdir",
        "sed -n 1p .git/worktrees/x/gitdir -i",
        "sed -n -i.bak 1p .git/worktrees/x/gitdir",
        "sed -ni 1p .git/worktrees/x/gitdir",
        "sed -n 1p .git/worktrees/x/gitdir > .git/x",
        "sed -n 1p .git/worktrees/x/gitdir | tee .git/x",
        "sed -n 1p .git/worktrees/x/gitdir && cp /tmp/h .git/x",
        "sed -n '1p;1w .git/x' .git/worktrees/x/gitdir",
        "sed -n '1w .git/x' .git/worktrees/x/gitdir",
        "sed -n 's/a/b/w .git/x' .git/worktrees/x/gitdir",
        "sed -n '1e cp /tmp/h .git/x' .git/worktrees/x/gitdir",
        "sed -n -f /tmp/s.sed .git/worktrees/x/gitdir",
        # An option after the first operand: sed then runs the later `-e`, and `1p` is a
        # file.
        "sed -n '1p' .git/worktrees/x/gitdir -e w",
        "sed -n 1p .git/worktrees/x/gitdir -e 'w .git/x'",
        "sed --debug -n 1p .git/worktrees/x/gitdir",
        "sed -n --posix 1p .git/worktrees/x/gitdir",
        "sed -n 1p .git/w*/x/gitdir",
        "sed -n 1p \"$D/.git/worktrees/x/gitdir\"",
        "sed -n \"$S\" .git/worktrees/x/gitdir",
        "/tmp/sed -n 1p .git/worktrees/x/gitdir",
        "env sed -n 1p .git/worktrees/x/gitdir",
        "X=1 sed -n 1p .git/worktrees/x/gitdir",
        "printf '%s\\n' -i | xargs sed -n 1p .git/worktrees/x/gitdir",
    )
    # A sed that only prints, which the hook-write check of the launch-start rule denies
    # and this ticket does not change: the git-directory rule sees no write in it. The
    # last two are row 2 of the ticket.
    SED_HOOK_CHECK = (
        "cd .git && sed -n 1p worktrees/x/gitdir",
    )
    # #1861 AC8 (template ADR 0070, Classes added with ticket 104.3): a sed that only
    # prints reads the hooks path it names, so the hook-write check allows it. The first
    # two were pinned as denied in `SED_HOOK_CHECK` until that ticket.
    SED_HOOK_READS = (
        "sed -n '1p' .git/hooks/pre-commit.sample",
        "sed -n 1p .git/hooks/pre-commit",
        "sed -n '1,20p' .git/hooks/pre-push.sample | head -5",
        "sed -n -e 1p -e 3p .git/hooks/pre-commit; wc -l .git/hooks/pre-commit",
    )
    # An inert awk reads it too for the hook-write check; the git-directory rule still
    # denies the line (`AWK_WRITES`), as it reads no awk on a path under hooks.
    AWK_HOOK_READS = (
        "awk 'NR==1' .git/hooks/pre-commit.sample",
        "awk '/exec/ {print NR}' .git/hooks/pre-commit",
        "awk -F : '{print $1}' .git/hooks/pre-commit | head -3",
    )
    # Every spelling of a sed or an awk that may write, run, or is not read, on a hooks
    # path: the hook-write check keeps its deny.
    HOOK_WRITES_KEPT = (
        "sed -i 's/a/b/' .git/hooks/pre-commit",
        "sed -i.bak 's/a/b/' .git/hooks/pre-commit",
        "sed --in-place 's/a/b/' .git/hooks/pre-commit",
        "sed --in-place=.bak 's/a/b/' .git/hooks/pre-commit",
        "sed -n 1p .git/hooks/pre-commit -i",
        "sed -e 1p -i .git/hooks/pre-commit",
        "sed -ni 1p .git/hooks/pre-commit",
        "sed -n '1w .git/hooks/x' README.md",
        "sed -n 'w /tmp/x' .git/hooks/pre-commit",
        "sed -n 's/a/b/w .git/hooks/x' README.md",
        "sed -n 's/a/b/e' .git/hooks/pre-commit",
        "sed '1e id' .git/hooks/pre-commit",
        "sed -n 'r .git/hooks/x' README.md",
        "sed -n 'W /tmp/x' .git/hooks/pre-commit",
        "sed -n 1p --expression='w .git/hooks/x' .git/hooks/pre-commit",
        "sed -n 1p .git/hooks/pre-commit -e 'w .git/hooks/x'",
        "sed -n -e1p -ew.git/hooks/x .git/hooks/pre-commit",
        "sed -f /tmp/s.sed .git/hooks/pre-commit",
        "sed --file=/tmp/s.sed .git/hooks/pre-commit",
        "sed -n 1p .git/hooks/pre-commit > .git/hooks/x",
        "sed -n 1p .git/hooks/pre-commit | tee .git/hooks/x",
        "sed -n 1p .git/hooks/pre-commit; cp /tmp/x .git/hooks/pre-commit",
        "sed -n 1p .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit",
        "sed -n 1p .git/hooks/$X", "sed -n 1p .git/hooks/*", "sed -n \"$S\" .git/hooks/x",
        "env sed -n 1p .git/hooks/pre-commit", "/bin/sed -n 1p .git/hooks/pre-commit",
        "X=1 sed -n 1p .git/hooks/pre-commit", "xargs sed -n 1p .git/hooks/pre-commit",
        "cd .git && sed -n 1p hooks/pre-commit",
        "sed -n 1p .git/hooks/pre-commit | sh",
        "awk '{print > \".git/hooks/pre-commit\"}' README.md",
        "awk '{print >> \"/tmp/x\"}' .git/hooks/pre-commit",
        "awk '{print | \"sh\"}' .git/hooks/pre-commit",
        "awk 'BEGIN{system(\"id\")}' .git/hooks/pre-commit",
        "awk '{\"date\" | getline d; print d}' .git/hooks/pre-commit",
        "awk -f /tmp/a.awk .git/hooks/pre-commit",
        "awk -i inplace '{print}' .git/hooks/pre-commit",
        "awk -v x=1 'NR==x' .git/hooks/pre-commit",
        "awk -e 'NR==1' .git/hooks/pre-commit",
        "awk 'NR==1' .git/hooks/pre-commit > .git/hooks/x",
        "awk 'NR==1' .git/hooks/pre-commit | tee .git/hooks/x",
        "awk \"$P\" .git/hooks/pre-commit", "env awk 'NR==1' .git/hooks/pre-commit",
        "awk 'NR==1' .git/hooks/pre-commit; cp /tmp/x .git/hooks/pre-commit",
    )

    def launch_kind(self, cmd):
        return policy._launch_start_kind(cmd, policy._line_commands(cmd))

    def test_a_printing_sed_reads_a_hooks_path(self):
        for cmd in self.SED_HOOK_READS:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.launch_kind(cmd))
                for agent in ("implementer", "integrator"):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "allow", decision.reason)

    def test_an_inert_awk_reads_a_hooks_path_for_the_hook_check(self):
        for cmd in self.AWK_HOOK_READS:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.launch_kind(cmd))

    def test_a_sed_or_awk_that_may_write_a_hook_keeps_the_deny(self):
        for cmd in self.HOOK_WRITES_KEPT:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.launch_kind(cmd), "hook")
                for agent in ("implementer", "integrator"):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=agent).action, "deny")
    # Review of PR #1891: a word that starts with `-` from the first operand on. GNU sed
    # reads an option wherever it stands, so the script may be that word (`--expression=`
    # as one word, the value of an `-e`) and `1p` a file; a `--`, a `-`, and an option that
    # writes nothing keep the sed out too, as any doubt denies.
    SED_OPTIONS_AFTER = tuple(
        "sed " + words + " .git/worktrees/x/gitdir" for words in (
            "1p --expression=w", "-n 1p --expression=w", "1p -n --expression=w",
            "-n 1p --expression='w .git/x'", "-n 1p '--expression=w .git/x'",
            "-n 1p \"--expression=w .git/x\"", "-n 1p --expression=1p",
            "-n -- 1p --expression=w", "-n 1p --expression w", "-n 1p -e w", "-n 1p -ew",
            "-n 1p --expr=w", "-n 1p --e w", "-n 1p -f /tmp/s.sed",
            "-n 1p --file=/tmp/s.sed", "-n 1p -f/tmp/s.sed", "-n 1p --in-place",
            "-n 1p --in-place=.bak", "-n 1p -i.bak", "-n 1p -I", "-n 1p -ni",
            "-n -- 1p -i", "-n 1p -s", "-n 1p -n", "-n 1p -E", "-n 1p --", "-n 1p -")
    ) + (
        "sed -n 1p .git/worktrees/x/gitdir --expression=w",
        "sed -n 1p .git/worktrees/x/gitdir -- -i",
        "sed -n 1p .git/worktrees/x/gitdir -",
        "sed -n -e 1p .git/worktrees/x/gitdir -i",
        "sed -n -e 1p .git/worktrees/x/gitdir --in-place",
        # After a `cd` into the git directory (row 13 of the ticket), where the script's
        # `w` names a file of it.
        "D=$PWD/.git; cd $D && sed p --expression=\"w HEAD\" /tmp/x",
        "D=$PWD/.git; cd $D && sed -n 1p --expression=\"w config\" /tmp/x",
        "D=$PWD/.git; cd $D && sed 1p -n --expression=\"w HEAD\" /tmp/x",
        "D=$PWD/.git; cd $D && sed p -e \"w HEAD\" /tmp/x",
        "D=$PWD/.git; cd $D && sed -n -e 'w HEAD' /tmp/x",
    )
    # Every other way GNU or BSD sed takes a script, a script file, or an in-place option,
    # before the first file operand, and every script command that writes, runs, or reads
    # a file, also after a harmless first command.
    SED_SPELLINGS = tuple(
        "sed " + words + " .git/worktrees/x/gitdir" for words in (
            # A script the policy reads, which writes.
            "-n -e w", "-n --expression w", "-n --expression=w",
            "-n --expression='w .git/x'", "-n -e 1p -e w", "-n -e 1p --expression=w",
            "-n --expression=1p --expression=w", "-n -e 1p -e 'w .git/x'",
            "-n -e '1p;w .git/x'", "-n --expression='1p;w .git/x'", "-n -- 'w .git/x'",
            "-n -s 'w .git/x'", "-E -n 's/a/b/w .git/x'", "-r -n '1e cp /tmp/h .git/x'",
            # A cluster or an abbreviation the policy does not read as an `-e`.
            "-ne w", "-ne 1p", "-Ene 1p", "-se 1p", "-n --exp 1p",
            # A script file.
            "-n --file=/tmp/s.sed", "-n --file /tmp/s.sed", "-nf /tmp/s.sed", "-n -f -",
            "-n -e 1p -f /tmp/s.sed",
            # In place, with or without a suffix, GNU and BSD.
            "-i -n 1p", "-n -i '' 1p", "-n --in-place 1p", "-n --in-place=.bak 1p",
            "-n --in-pl 1p", "-n --i 1p", "-n -I 1p", "-n -I .bak 1p", "-in 1p",
            "-Eni 1p", "-si 1p", "-rni 1p", "-n -E -i 1p", "-n -r -s -i -e 1p",
            "-n -e 1p -i",
            # An option the policy does not know, or a script that is an option's name.
            "-n --follow-symlinks 1p", "-n --sandbox 1p", "-n -l 5 1p",
            "-n --line-length=5 1p", "-n -a 1p", "-n -x 1p", "-- -n 1p",
            "-n -- --expression=w",
            # A command that writes (`w`, `W`), runs (`e`), or reads a file (`r`, `R`),
            # and an `s` command with the flag `w` or `e`.
            "-n 'w .git/x'", "-n 'W .git/x'", "-n '$W .git/x'", "-n 'e'",
            "-n 'r .git/config'", "-n 'R .git/config'", "-n 's/a/b/gw .git/x'",
            "-n 's/a/b/e'", "-n 's/a/b/pe'", "-n 's|a|b|w .git/x'", "-n '1!w .git/x'",
            "-n '/x/w .git/x'", "-n '1,3w .git/x'",
            # The same after a harmless first command, joined by `;`, a newline, a
            # block, or nothing the policy reads as an end.
            "-n '1p; 1w .git/x'", "-n '1p\nw .git/x'", "-n '1p\n1e cp /tmp/h .git/x'",
            "-n '1p;e'", "-n '1p;s/a/b/w .git/x'", "-n '1p;s/a/b/e'",
            "-n 's/a/b/;s/c/d/w .git/x'", "-n '1p;r .git/config'",
            "-n '1p;R .git/config'", "-n '{p;w .git/x\n}'", "-n '1{w .git/x\n}'",
            "-n 'p w .git/x'", "-n 'pw'", "-n '1p}'", "-n 'a\\\nx'",
            "-n 's/a/b\\\nw .git\\/x/'"))
    # Spellings the read class takes for no plain print either, whose decision this ticket
    # leaves as on the base: the base counts no destination for them
    # (`_launch_git_dir_destinations` reads no glued `-e` or `-f` value and no abbreviated
    # long option), so only the class is pinned here, not the decision.
    SED_UNREAD = tuple(
        "sed " + words + " .git/worktrees/x/gitdir" for words in (
            "-n -e1p", "-n -ew", "-n -e'w .git/x'", "-n -f/tmp/s.sed", "-n --expr=1p",
            "-n --fil=/tmp/s.sed"))

    @staticmethod
    def sed_prints(cmd):
        """Whether the read class takes each command of the line for a sed that only
        prints (`_launch_sed_prints`)."""
        return [policy._launch_sed_prints(c)
                for c in policy._line_commands(cmd, mark=True) if c.words]

    def test_a_sed_that_only_prints_reads_its_file_operands(self):
        self.assert_allowed(self.SED_PRINTS)
        for cmd in self.SED_PRINTS:
            with self.subTest(cmd=cmd):
                self.assertIn(True, self.sed_prints(cmd))

    def test_a_sed_that_may_write_keeps_its_deny(self):
        self.assert_denied(self.SED_WRITES)
        for cmd in self.SED_WRITES:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_git_dir_writes(cmd), "destination")

    def test_a_printing_sed_the_hook_check_denies_is_no_write_to_this_rule(self):
        for cmd in self.SED_HOOK_CHECK:
            with self.subTest(cmd=cmd):
                self.assertIsNone(policy._launch_git_dir_writes(cmd))
                decision = policy.evaluate(cmd, {}, agent="implementer")
                self.assertEqual((decision.action, decision.reason),
                                 ("deny", GIT_PROGRAM_WRITE_REASONS["hook"]))

    def test_a_sed_option_after_the_first_operand_keeps_the_deny(self):
        self.assert_denied(self.SED_OPTIONS_AFTER)
        for cmd in self.SED_OPTIONS_AFTER:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_git_dir_writes(cmd), "destination")
                self.assertNotIn(True, self.sed_prints(cmd))

    def test_every_spelling_of_a_sed_script_or_write_keeps_the_deny(self):
        self.assert_denied(self.SED_SPELLINGS)
        for cmd in self.SED_SPELLINGS:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_git_dir_writes(cmd), "destination")
                self.assertNotIn(True, self.sed_prints(cmd))
        for cmd in self.SED_UNREAD:
            with self.subTest(cmd=cmd):
                self.assertNotIn(True, self.sed_prints(cmd))

    # AC1, row 3, and AC2, row 8: on a line that can run none of its text, an inert `awk`
    # is no code that may write the paths the line names, and its program text is data, a
    # literal name of the git directory included.
    AWK_READS = (
        "awk 'NR==1' .git/HEAD",
        "awk '/\\.git\\/config/ {print NR}' README.md",
        "cat .git/HEAD | awk '{print $2}'",
        "awk -F: '{print $1}' .git/packed-refs | head -3",
        "grep -c x .git/HEAD; awk 'NR==1' .git/worktrees/x/gitdir",
        "sed -n '/\\.git/p' README.md | head -3; awk '{print NR}' README.md",
        "awk '/GIT_DIR/ {print}' README.md",
        "awk '/--git-dir/' docs/x.md && wc -l docs/x.md",
    )
    AWK_WRITES = (
        # A configuration file or a hooks path of the git directory beside an awk: the
        # first two are the lines of `test_an_inert_awk_keeps_the_git_directory_check`.
        "awk '{print $1}' /r/.git/config",
        "awk 'BEGIN{print 1}'; cat /r/.git/config",
        "awk 'NR==1' .git/config",
        "awk 'NR==1' /r/.git/modules/m/config",
        "awk 'NR==1' .git",
        "awk 'NR==1' .git/hooks/pre-commit",
        "awk 'NR==1' .git/hooks/pre-commit.sample",
        # The output of the awk goes to a file, a shell, or a runner.
        "awk 'NR==1' .git/HEAD > .git/x",
        "awk 'NR==1' .git/HEAD > /tmp/x",
        "awk 'NR==1' .git/HEAD | tee .git/x",
        "awk 'NR==1' .git/HEAD | sh",
        "awk 'NR==1' .git/HEAD | xargs cp /tmp/h",
        "awk '/\\.git\\/config/ {print NR}' README.md | sh",
        "awk '/\\.git\\/config/ {print NR}' README.md > /tmp/r.sh",
        # The program redirects, pipes, or runs a command.
        "awk '{print > \".git/x\"}' .git/HEAD",
        "awk '{print > \"/tmp/x\"}' .git/HEAD",
        "awk '{print | \"sh\"}' .git/HEAD",
        "awk '{system(\"cp /tmp/h .git/x\")}' .git/HEAD",
        "awk '/\\.git\\/config/ {print > \"/tmp/x\"}' README.md",
        # Another command of the line may write or may read the line's text.
        "awk 'NR==1' .git/HEAD; sh /tmp/r.sh",
        "awk 'NR==1' .git/HEAD && cp /tmp/h /tmp/k",
        "awk '/\\.git/ {print}' README.md; eval \"$_\"",
        "git log --oneline | awk '/\\.git/ {print}'",
        "cd .git && awk 'NR==1' HEAD",
        "X=$(awk 'NR==1' .git/HEAD)",
        "( awk 'NR==1' .git/HEAD )",
        "sed -i 's/a/b/' .git/HEAD && awk '{print}' /tmp/x",
        "sed -n '1w .git/x' README.md | awk '{print NR}'",
        # A sed option after the first operand: sed runs the later `-e`, which the line
        # of readers must not hide from the reading.
        "sed -n '1p' /tmp/x -e 'w .git/HEAD'; awk '{print}' /tmp/y",
        "sed -n '1p' /tmp/x -e 'w .git/HEAD' | head -1; awk '{print}' /tmp/y",
        "sed -n '1p' /tmp/x -e '1e cp /tmp/h .git/HEAD' | head -1; awk '{print}' /tmp/y",
        # Not the bare awk with one single-quoted program, or a word the shell expands.
        "awk -f /tmp/p.awk .git/HEAD",
        "awk -i inplace 'NR==1' .git/HEAD",
        "env awk 'NR==1' .git/HEAD",
        "/tmp/awk 'NR==1' .git/HEAD",
        "awk \"NR==1\" .git/HEAD",
        "awk 'NR==1' \"$D/.git/HEAD\"",
        "awk 'NR==1' .gi?/HEAD",
        "awk 'NR==1' '.gi?'",
        "awk '{print}' '.gi' 't/HEAD'",
    )
    # Review of PR #1891: beside an awk that reads the git directory, a sed whose script
    # the policy has not read as inert keeps the line read whole, so the awk stays code
    # (kind "code"). First a word that starts with `-` from the first operand on, then
    # each other spelling of a script, a script file, or a suffix.
    SED_BESIDE_AWK = tuple(
        "sed " + words + "; awk 'NR==1' .git/HEAD" for words in (
            "-n '1p' '--expression=1e sh /tmp/r.sh' /tmp/x",
            "-n '1p' '--expression=w /tmp/r.sh' /tmp/x", "'1p' '--expression=e' /tmp/x",
            "-n '1p' '--expression=s/a/b/w x' /tmp/x | head -1",
            "-n -- '1p' '--expression=e' /tmp/x", "-n '1p' /tmp/x '--expression=e'",
            "-n '1p' /tmp/x -e 'e'", "-n '1p' -e 'e' /tmp/x", "-n '1p' '-ee' /tmp/x",
            "-n '1p' '-f/tmp/s.sed' /tmp/x", "-n '1p' '--file=/tmp/s.sed' /tmp/x",
            "-n '1p' '--expr=e' /tmp/x", "-n '1p' /tmp/x -i", "-n '1p' -s /tmp/x",
            "-n '1p' -- /tmp/x", "-n '1p' /tmp/x -",
            "-n '--expression=e' /tmp/x", "-n --expression=e /tmp/x", "-n -e 'e' /tmp/x",
            "-n -e '1p;e' /tmp/x", "-n '1p\ne' /tmp/x", "-n 's/a/b/e' /tmp/x",
            "-n 's/a/b/w /tmp/r' /tmp/x", "-n '1e sh /tmp/r.sh' /tmp/x",
            "-n 'r /tmp/r' /tmp/x", "-n -f /tmp/s.sed /tmp/x", "-n -f/tmp/s.sed /tmp/x",
            "-n --file=/tmp/s.sed /tmp/x", "-ne '1p' /tmp/x", "-n -e'e' /tmp/x",
            "-n '-ee' /tmp/x", "-n -i.bak '1p' /tmp/x", "-n --in-place=.bak '1p' /tmp/x",
            "-n -I '1p' /tmp/x", "-ni '1p' /tmp/x")
    ) + (
        "sed -n '1p' '--expression=w .git/HEAD' /tmp/x; awk '{print}' /tmp/y",
        # In place, BSD sed takes the next word for its suffix, and the script is the
        # word the policy read as a file: one that names the git directory may write it.
        "sed -i 'p' 'w .git/HEAD' /tmp/x; awk '{print}' /tmp/y",
        "sed -i 'p' 'w .git/config' /tmp/x; awk '{print}' /tmp/y",
        "sed --in-place 'p' 'w .git/HEAD' /tmp/x; awk '{print}' /tmp/y",
        "sed -n -i '1p' /tmp/x 'w .git/HEAD'; awk '{print}' /tmp/y",
        "sed -n -i -e '1p' 'w .git/HEAD' /tmp/x | head -1; awk '{print}' /tmp/y",
    )
    # An in-place sed of inert scripts beside an awk stays allowed (row 7 of the ticket),
    # a script that names the git directory included: the scripts are data.
    SED_IN_PLACE_BESIDE_AWK = (
        "sed -i '1s/.*/x/' /tmp/x.txt && awk '{print length}' /tmp/x.txt",
        "sed -i '1s/.*/x/' /tmp/x.txt && awk 'NR==1' .git/HEAD",
        "sed -i '/\\.git/d' /tmp/x.txt && awk '{print length}' /tmp/x.txt",
    )
    # Every way an awk takes another program, a library, or an option: none is the bare
    # awk with one single-quoted program, so each stays code beside the git directory.
    AWK_OPTIONS = tuple(
        "awk " + words + " .git/HEAD" for words in (
            "-f /tmp/p.awk", "-f/tmp/p.awk", "--file=/tmp/p.awk", "--file /tmp/p.awk",
            "'-f' /tmp/p.awk", "'NR==1' -f /tmp/p.awk", "-F: -f /tmp/p.awk",
            "-F -f /tmp/p.awk", "-F: '-f/tmp/p.awk'", "-f /tmp/p.awk '/x/'",
            "'/x/' -f /tmp/p.awk", "-v x=1 'NR==1'", "-vx=1 'NR==1'",
            "--assign=x=1 'NR==1'", "'NR==1' -v x=1", "-v x=1 '/x|y/'",
            "-i inplace 'NR==1'", "-iinplace 'NR==1'", "--include=inplace 'NR==1'",
            "'NR==1' -i inplace", "-e 'NR==1'", "--source='NR==1'", "--source 'NR==1'",
            "-E /tmp/p.awk", "--exec=/tmp/p.awk", "-l filefuncs 'NR==1'",
            "--load=filefuncs 'NR==1'", "-W exec=/tmp/p.awk", "-- 'NR==1'",
            "-F: -- 'NR==1'", "-o/tmp/o 'NR==1'", "--pretty-print=/tmp/o 'NR==1'",
            "-p/tmp/o 'NR==1'", "-d/tmp/o 'NR==1'", "-D 'NR==1'",
            "'@include \"/tmp/p.awk\"'", "'@load \"filefuncs\"'",
            "'BEGIN{system(\"sh /tmp/r.sh\")}'", "'{\"sh /tmp/r.sh\" | getline}'",
            "'{print >> \"/tmp/x\"}'", "'{printf \"x\" > \"/tmp/x\"}'",
            "'{print |& \"sh\"}'", "'{getline x < \"/tmp/r\"}'")
    ) + (
        "awk 'NR==1' .git/HEAD -f /tmp/p.awk",
        "awk '/x/' .git/HEAD -i inplace",
    )

    # AC2, row 6: the pattern argument of a `grep` on such a line is data, in single or
    # double quotes, so `.*` in it is no glob and a literal name in it names no path.
    GREP_PATTERNS = (
        "grep -E \"^(a|b).*\" README.md | awk -F: '{print $1}'",
        "grep -E '^(a|b).*' README.md | awk -F: '{print $1}'",
        "grep -c \"(x).*\" /tmp/out.txt; awk '{print}' /tmp/out.txt",
        "grep -n \"\\.git/\" README.md | awk -F: '{print $1}'",
        "grep -rn --ignore-case \"ran .*\" docs | awk -F: '{print $1}'",
        "egrep '(a|b).*' docs/x.md | head -3 | awk '{print NR}'",
    )
    GREP_KEPT = (
        # The policy cannot tell which word is the pattern.
        "grep -e '.*' README.md | awk '{print}'",
        "grep -f /tmp/p '.*' | awk '{print}'",
        "grep '.*' -r docs | awk '{print}'",
        "grep -A 2 '.*' /tmp/x | awk '{print}'",
        # An option that takes a pattern, a pattern file, a glob, or a value, or one the
        # policy does not know: grep writes and runs nothing, but the pattern has no
        # place the policy can name, so no word is data.
        "grep --file /tmp/p '.*' | awk '{print}'",
        "grep --regexp='.*' README.md | awk '{print}'",
        "grep -r --include='*.md' '.*' docs | awk '{print}'",
        "grep -r --exclude='*.md' '.*' docs | awk '{print}'",
        "grep -r --exclude-dir='.g*' '.*' docs | awk '{print}'",
        "grep -r --exclude-from=/tmp/x '.*' docs | awk '{print}'",
        "grep --color=always '.*' README.md | awk '{print}'",
        "grep --binary-files=text '.*' README.md | awk '{print}'",
        "grep --label=x '.*' README.md | awk '{print}'",
        "grep -m 1 '.*' README.md | awk '{print}'",
        "grep -5 '.*' README.md | awk '{print}'",
        "grep -X egrep '.*' README.md | awk '{print}'",
        "grep -- '.*' README.md | awk '{print}'",
        "grep -c '.*' README.md -f /tmp/p | awk '{print}'",
        "grep -c \".*\" README.md --include='.g*' | awk '{print}'",
        # Only the pattern is data: a pattern file and a file operand stay read.
        "grep -f .git/config x | awk '{print}'",
        "grep -c '.g*' '.g*' | awk '{print}'",
        "grep -rn '.*' '.gi?' | awk '{print}'",
        "grep -c x .git/hooks/pre-commit | awk '{print}'",
        # The line may run its text, or writes the awk's output.
        "grep -E \"^(a|b).*\" README.md | awk -F: '{print $1}' | sh",
        "grep -E \"^(a|b).*\" README.md | awk -F: '{print $1}' > /tmp/x",
        "grep -E \"^(a|b).*\" README.md | awk -F: '{print $1}'; eval \"$_\"",
        "grep -E \"^(a|b).*\" README.md | xargs awk '{print}'",
        # A file operand stays read, and the program is the bare grep.
        "grep -E \"^(a|b).*\" '.gi?' | awk '{print}'",
        "grep -E \"^(a|b).*\" .gi?/HEAD | awk '{print}'",
        "grep -E \"^(a|b).*\" .git/config | awk '{print}'",
        "rg \".*\" README.md | awk '{print}'",
        "git grep -E \"^(a|b).*\" | awk '{print}'",
        "env grep -E \"^(a|b).*\" README.md | awk '{print}'",
        "/tmp/grep -E \"^(a|b).*\" README.md | awk '{print}'",
    )

    # AC3, rows 9 to 11 (#1773): the target of a `cd` held in a variable that the line
    # assigns once from an environment variable is judged as the path written out.
    CD_VARIABLES = (
        "D=$PWD/sub; cd $D && cp a b",
        "D=$HOME/sub; cd $D && $R check",
        "D=$PWD/sub; (cd $D && ls); R=/opt/bin/ruff; $R check src",
        "D=$PWD/sub; cd $D && ls > out.txt",
        "A=$PWD; B=$A/sub; cd $B && cp a b",
        "D=\"$PWD/sub\"; cd \"$D\" && python3 -m unittest > out.txt 2>&1",
        "D=$HOME/sub; pushd $D && cp a b",
        "D=${TMPDIR}/w; cd $D && touch x",
        "D=$PWD/sub; cd $D/$(date +%s) && cp a b",
    )
    # Row 12: allowed on the base, and still.
    CD_WRITTEN_OUT = (
        "cd $PWD/sub && cp a b",
        "D=/a/b; cd $D && $R check",
        "cd $D && cp a b",
    )
    # AC4, row 13 and its neighbours: each keeps kind "destination".
    CD_KEPT = (
        # The value or the target spells the git directory, also through two assignments,
        # through a glob, or once an unread variable is empty.
        "D=$PWD/.git; cd $D && $R check",
        "cd .git && $R check",
        "A=.git; B=$PWD/$A; cd $B && cp a b",
        "A=$PWD/.git; B=$A/hooks; cd $B && cp a b",
        "D=$PWD/sub; cd $D/.git && cp a b",
        "D=$PWD/sub; cd $D; cd .git && cp a b",
        "D=$PWD/.gi?; cd $D && cp a b",
        "D=$X.gi; cd ${D}t && cp a b",
        "D=$PWD; E=$D/.gi; cd ${E}t && cp a b",
        "D=${PWD%/*}/.gi; cd ${D}t && cp a b",
        "D=$PWD/hoo; cd ${D}ks && cp a b",
        # A variable with more than one assignment, or one the line transforms.
        "D=$PWD/.gi; D+=t; cd $D && cp a b",
        "D=$PWD/.gi; D=${D}t; cd $D && cp a b",
        "D=$PWD/sub; D=.git; cd $D && cp a b",
        "D=$PWD/sub; for D in x .git; do cd $D && cp a b; done",
        "D=$PWD/sub; cd ${D/sub/.git} && cp a b",
        "D=$PWD/sub; cd ${D%sub}.git && cp a b",
        # A name filled at run time, and a substitution that may print any text.
        "read D; cd $D && cp a b",
        "D=$PWD/sub; printf -v D .git; cd $D && cp a b",
        "D=$(cat f); cd $D && cp a b",
        "D=$PWD/sub; X=$(cat f); cd $D && cp a b",
        "D=$PWD/sub; cd $D/$(cat f) && cp a b",
        # The line names the git directory elsewhere.
        "D=$PWD/sub; cd $D && cp a b; cat .git/HEAD",
        "D=$PWD/sub; cd $D && cp a hooks/x",
        "D=$PWD/sub; cd $D && cp a b > .git/x",
        # The value used as anything but a `cd` target keeps today's reading.
        "D=$PWD/sub; cp a $D/b",
        "D=$PWD/sub; echo x > $D/f",
        "D=$PWD/sub; env -C $D cp a b",
    )

    def test_a_cd_into_a_variable_path_is_judged_as_the_path_written_out(self):
        self.assert_allowed(self.CD_VARIABLES)
        self.assert_allowed(self.CD_WRITTEN_OUT)

    def test_a_cd_the_policy_cannot_read_keeps_its_deny(self):
        self.assert_denied(self.CD_KEPT + ("D=$PWD/sub; ln -s $D /tmp/l",))
        for cmd in self.CD_KEPT:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_git_dir_writes(cmd), "destination")

    # AC5: a deny of kind "destination" that remains because a `cd` target or a destination
    # could not be read names that word, a substitution shown as `$(...)`.
    CD_UNREAD = "a `cd` target the policy cannot read"
    DESTINATION_UNREAD = "a destination the policy cannot read"
    UNREAD_WORDS = (
        ("read D; cd $D && cp a b", "$D", CD_UNREAD),
        ("D=$(cat f); cd $D && cp a b", "$D", CD_UNREAD),
        ("D=$PWD/sub; cd $D && cp a b; cat .git/HEAD", "$D", CD_UNREAD),
        ("D=$PWD/.gi; D+=t; cd \"$D\" && ls > out.txt", "$D", CD_UNREAD),
        ("D=$PWD/sub; cp a $D/b", "$D/b", DESTINATION_UNREAD),
        ("D=$PWD/sub; echo x > $D/f", "$D/f", DESTINATION_UNREAD),
        ("echo x > \"/tmp/$(git branch --show-current).md\"", "/tmp/$(...).md",
         DESTINATION_UNREAD),
        ("printf \".git/\\n\" >> \"$TMPDIR/x\"", "$TMPDIR/x", DESTINATION_UNREAD),
        ("read D; cp a \"$D\"", "$D", DESTINATION_UNREAD),
    )
    # A word that spells the git directory was read: the reason stays as it was.
    SPELLED_WORDS = (
        "cat x > .git/HEAD",
        "cp a .git/x",
        "D=$PWD/.git; cd $D && $R check",
        "A=.git; B=$PWD/$A; cd $B && cp a b",
        "D=.git/x; cp a $D",
    )

    def test_a_destination_deny_names_the_word_the_policy_could_not_read(self):
        for cmd, word, how in self.UNREAD_WORDS:
            with self.subTest(cmd=cmd):
                expected = _GIT_DIR_WRITE_REASON.format(
                    "a redirection or a program's destination (the word `" + word + "`, "
                    + how + ")")
                decision = policy.evaluate(cmd, {}, agent="implementer")
                self.assertEqual((decision.action, decision.reason), ("deny", expected))

    def test_a_destination_deny_of_a_spelled_word_keeps_its_reason(self):
        for cmd in self.SPELLED_WORDS:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent="implementer")
                self.assertEqual((decision.action, decision.reason),
                                 ("deny", GIT_DIR_WRITE_REASONS["destination"]))

    # AC2, row 5: a bare `python3 -m unittest` run may stand on such a line, and an awk
    # program that is one regular expression is inert to this rule, its `|` an alternation.
    UNITTEST = "python3 -m unittest discover -s tests"
    SUMMARY = "awk '/FAIL|^Ran .* tests/'"
    TEST_RUN_SUMMARIES = (
        "python3 -m unittest discover -s tests -p 'test_*.py' 2>&1 "
        "| awk '/FAIL|ERROR|^Ran .* tests/'",
        "python3 -m unittest discover -s .agents/policy/tests -p 'test_integrity*' 2>&1 "
        "| awk '/^Ran .* tests|FAILED|OK/'",
        "python3 -m unittest tests.test_x 2>&1 | tail -5 | " + SUMMARY,
        "cat /tmp/out.txt | awk '/FAIL|ERROR|^Ran .* tests/'",
        SUMMARY + " /tmp/out.txt",
        "awk -F: '/FAIL|^Ran .* tests/' /tmp/out.txt | head -3",
        UNITTEST + " 2>&1 | awk '/^Ran .*/ {print}'",
        UNITTEST + " | awk -F: '/^Ran .*/ {print $1}'",
        "python3 -m unittest 2>&1 | grep -c \"^Ran .*\"; awk '/^Ran .*/' /tmp/x",
    )
    TEST_RUN_KEPT = (
        # The awk has an action, a second pattern, a pipe, or text after its expression.
        UNITTEST + " -p 'test_*.py' 2>&1 | awk '/FAIL|ERROR|^Ran .* tests/ {print | \"sh\"}'",
        UNITTEST + " 2>&1 | awk '/FAIL|^Ran .* tests/ {print}'",
        "awk '/FAIL|^Ran .* tests/ {print}' /tmp/x",
        "awk '/FAIL|^Ran .* tests/; /c/' /tmp/x",
        "awk '/^Ran .* / | \"sh\"' /tmp/x",
        "awk '/^Ran [/]| .* | \"sh\"/' /tmp/x",
        # Its output goes to a shell, a file, or a runner, or the line may run its text.
        UNITTEST + " 2>&1 | " + SUMMARY + " | sh",
        UNITTEST + " 2>&1 | " + SUMMARY + " > /tmp/r.sh",
        UNITTEST + " 2>&1 | " + SUMMARY + " | xargs cp /tmp/h",
        UNITTEST + " 2>&1 | " + SUMMARY + "; eval \"$_\"",
        UNITTEST + " 2>&1 | " + SUMMARY + " && cp /tmp/h /tmp/k",
        "( python3 -m unittest 2>&1 | " + SUMMARY + " )",
        "python3 -m unittest 2>&1 | " + SUMMARY + " &",
        SUMMARY + " /tmp/x | python3 -m unittest",
        # The run is not the bare `python3 -m unittest` in literal words with `2>&1`.
        "python3 /tmp/x.py 2>&1 | " + SUMMARY,
        "python3 -c 'print(1)' | " + SUMMARY,
        "pytest -q 2>&1 | " + SUMMARY,
        "python3 -m pytest -q 2>&1 | " + SUMMARY,
        "env python3 -m unittest 2>&1 | " + SUMMARY,
        "PYTHONPATH=. python3 -m unittest 2>&1 | " + SUMMARY,
        "/tmp/python3 -m unittest 2>&1 | " + SUMMARY,
        "python3 -m unittest \"$T\" 2>&1 | " + SUMMARY,
        "python3 -m unittest $(cat /tmp/t) 2>&1 | " + SUMMARY,
        UNITTEST + " > /tmp/o.txt 2>&1; " + SUMMARY + " /tmp/o.txt",
        UNITTEST + " 2>/tmp/e | " + SUMMARY,
        UNITTEST + " 2>&1 >/tmp/o | " + SUMMARY,
        # The awk is not the bare program with one single-quoted text, or a word of the
        # line outside the data still names the git directory or a glob of it.
        "awk \"/FAIL|^Ran .* tests/\" /tmp/x",
        "awk -v 'x=1' '/FAIL|^Ran .* tests/' /tmp/x",
        "awk -f /tmp/p '/FAIL|^Ran .* tests/' /tmp/x",
        SUMMARY + " '.gi?'",
        SUMMARY + " /r/.git/config",
        UNITTEST + " -p '.g*' 2>&1 | awk '/FAIL|ERROR/'",
        "python3 -m unittest .gi?/x 2>&1 | awk '/FAIL|ERROR/'",
    )

    def test_a_unittest_run_summarised_by_a_one_pattern_awk_is_allowed(self):
        self.assert_allowed(self.TEST_RUN_SUMMARIES)

    def test_a_summary_line_that_may_run_or_write_keeps_its_deny(self):
        self.assert_denied(self.TEST_RUN_KEPT)

    def test_a_grep_pattern_on_a_line_of_readers_is_data(self):
        self.assert_allowed(self.GREP_PATTERNS)

    def test_a_grep_line_the_policy_cannot_read_keeps_its_deny(self):
        self.assert_denied(self.GREP_KEPT)

    def test_an_inert_awk_on_a_line_of_readers_reads_the_git_directory(self):
        self.assert_allowed(self.AWK_READS)

    def test_an_awk_line_that_may_write_keeps_its_deny(self):
        self.assert_denied(self.AWK_WRITES)

    def test_a_sed_script_the_policy_has_not_read_keeps_the_awk_code(self):
        self.assert_denied(self.SED_BESIDE_AWK)
        for cmd in self.SED_BESIDE_AWK:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_git_dir_writes(cmd), "code")
                self.assertIsNone(policy._launch_git_dir_read_words(cmd))
        self.assert_allowed(self.SED_IN_PLACE_BESIDE_AWK)

    def test_an_awk_given_another_program_or_an_option_stays_code(self):
        self.assert_denied(self.AWK_OPTIONS)
        for cmd in self.AWK_OPTIONS:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_git_dir_writes(cmd), "code")

    def test_the_main_session_never_reaches_the_rule(self):
        # AC4: the rule judges subagent lines only, so no line of this class is denied to
        # the main session as a write into the git directory or of a file git may run.
        lines = (self.SED_PRINTS + self.SED_WRITES + self.SED_HOOK_CHECK
                 + self.SED_OPTIONS_AFTER + self.SED_SPELLINGS + self.SED_UNREAD
                 + self.SED_BESIDE_AWK + self.SED_IN_PLACE_BESIDE_AWK + self.AWK_OPTIONS
                 + self.AWK_READS + self.AWK_WRITES
                 + self.GREP_PATTERNS + self.GREP_KEPT + self.TEST_RUN_SUMMARIES
                 + self.TEST_RUN_KEPT + self.CD_VARIABLES + self.CD_WRITTEN_OUT
                 + self.CD_KEPT + tuple(cmd for cmd, _, _ in self.UNREAD_WORDS)
                 + self.SPELLED_WORDS)
        for cmd in lines:
            with self.subTest(cmd=cmd):
                reason = policy.evaluate(cmd, {}).reason or ""
                self.assertNotIn("git directory through", reason)
                self.assertNotIn("This line may write a git hook", reason)

    def test_the_reason_names_the_kept_word_of_an_awk_line(self):
        for cmd, word in (("awk '/\\.git/ {print}' /r/.git/config", ".git/config"),
                          ("awk 'BEGIN{print 1}'; cat /r/.git/config", ".git/config"),
                          ("awk '/\\.git/' x; cat .git/hooks/pre-commit",
                           ".git/hooks/pre-commit")):
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_git_dir_writes(cmd), "code")
                self.assertEqual(policy._launch_git_dir_code_word(cmd), (word, ""))


class GitDirWriteHolesTest(unittest.TestCase):
    """#1892 (template ADR 0070, the rows of issue #1892 in its amendment's table): the
    writes into the git directory that the reviews of Sprint 104 found the subagent
    git-directory rule allowed. Each row of the ticket is pinned verbatim, then its
    neighbours: the other spellings of the same write. Lines are only classified, never
    run."""

    ROLES = ("implementer", "integrator", "general-purpose")

    def assert_denied(self, lines, kind="destination"):
        for cmd in lines:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_git_dir_writes(cmd), kind)
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("git directory through", decision.reason)

    def assert_allowed(self, lines):
        for cmd in lines:
            with self.subTest(cmd=cmd):
                self.assertIsNone(policy._launch_git_dir_writes(cmd))
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "allow", decision.reason)

    # Rows 1 to 4 of the ticket, verbatim (AC1): a `sed` script that writes a file of the
    # git directory, in each option spelling the rule did not read, and a script file.
    SED_ROWS = (
        "sed 'w .git/config' /tmp/x",
        "sed -n 'w .git/HEAD' /tmp/x",
        "sed -n '1p' /tmp/x -e 'w .git/config'",
        "sed -n -e'w .git/x' f",
        "sed -n -f/tmp/s.sed f",
        "sed -n --expr='w .git/x' f",
        "sed -n --fil=/tmp/s.sed f",
        "echo x | sed 'w .git/HEAD'",
        "sed -i 'p' 'w.git/HEAD' /tmp/x",
    )
    # Each script that writes, runs, or names a file of the git directory, in each way GNU
    # or BSD sed takes a script, and behind a wrapper, a runner, or a path.
    SED_SCRIPTS = (
        "w .git/x", "W .git/x", "w.git/x", "1,3w .git/x", "$w .git/config", "/x/w .git/x",
        "s/a/b/w .git/x", "s/a/b/gw .git/x", "s|a|b|w.git/x", "1p;w .git/x",
        "1p\nw .git/x", "{w .git/x\n}", "1!W /r/.git/x", "w ../.git/HEAD",
        "w /r/x.git/config", "e cp /tmp/h .git/config", "1e cp /tmp/h .git/x",
        "s/a/cp x .git\\/x/e",
    )
    SED_FORMS = (
        "sed '{}' /tmp/x", "sed -n '{}' /tmp/x", "sed -e '{}' /tmp/x", "sed -e'{}' /tmp/x",
        "sed -ne '{}' /tmp/x", "sed -ne'{}' /tmp/x", "sed -Ene '{}' /tmp/x",
        "sed --expression='{}' /tmp/x", "sed --expression '{}' /tmp/x",
        "sed --expr='{}' /tmp/x", "sed --e '{}' /tmp/x", "sed '--expression={}' /tmp/x",
        "sed -n 1p /tmp/x -e '{}'", "sed -n 1p /tmp/x --expression='{}'",
        "sed -n 1p /tmp/x -e'{}'", "sed /tmp/x -n -e '{}'", "sed -s -- '{}' /tmp/x",
        "sed -E -n -e 1p -e '{}' /tmp/x", "sed --debug '{}' /tmp/x",
        "sed --posix -n '{}' /tmp/x", "sed --sandbox '{}' /tmp/x", "echo x | sed '{}'",
        "echo x | sed -n '{}'", "cat /tmp/x | sed -e '{}' | head -1", "sed '{}' < /tmp/x",
        "sed -i '{}' /tmp/x", "sed -i.bak '{}' /tmp/x", "sed --in-place=.bak '{}' /tmp/x",
        "sed -i 'p' '{}' /tmp/x", "sed -I 'p' '{}' /tmp/x", "sed -n -i '' '{}' /tmp/x",
        "sed --in-place 'p' '{}' /tmp/x", "env sed '{}' /tmp/x", "/bin/sed '{}' /tmp/x",
        "X=1 sed '{}' /tmp/x", "timeout 5 sed '{}' /tmp/x", "nice sed '{}' /tmp/x",
        "xargs sed '{}' < /tmp/l", "find /tmp -name x -exec sed '{}' {{}} \\;",
        "gsed '{}' /tmp/x", "sed '{}' /tmp/x; cat /tmp/y", "cat /tmp/y && sed '{}' /tmp/x",
        "if true; then sed '{}' /tmp/x; fi", "( sed '{}' /tmp/x )",
    )
    SED_SPELLED = (lambda scripts, forms: tuple(
        form.format(script) for script in scripts for form in forms))(SED_SCRIPTS, SED_FORMS)
    # A script file, which the policy cannot read, in each spelling of the option, and a
    # script read from standard input (AC1): it may write into the git directory.
    SED_SCRIPT_FILES = (
        "sed -f /tmp/s.sed /tmp/x", "sed -f/tmp/s.sed /tmp/x", "sed --file=/tmp/s.sed /tmp/x",
        "sed --file /tmp/s.sed /tmp/x", "sed --fil=/tmp/s.sed /tmp/x", "sed --f /tmp/s.sed f",
        "sed -nf /tmp/s.sed /tmp/x", "sed -Ef/tmp/s.sed /tmp/x", "sed -n -f s.sed README.md",
        "sed -n 1p /tmp/x -f /tmp/s.sed", "sed -n -e 1p -f /tmp/s.sed /tmp/x",
        "sed --debug -f /tmp/s.sed /tmp/x", "echo 'w .git/HEAD' | sed -f - /tmp/x",
        "echo 'w .git/HEAD' | sed -f /dev/stdin /tmp/x", "sed -f /dev/stdin /tmp/x < /tmp/s",
        "cat /tmp/s.sed | sed -nf- /tmp/x", "env sed -f /tmp/s.sed /tmp/x",
        "xargs sed -f /tmp/s.sed < /tmp/l", "sed -i -f /tmp/s.sed /tmp/x",
        # An option the policy does not know may be one that takes a script.
        "sed -x 'p' /tmp/x", "sed --unknown=1 p /tmp/x", "sed -n -l 5 'p' /tmp/x",
    )
    # A script held in a variable, built by a substitution, or relative to a `cd` into
    # the git directory: the policy cannot tell what it writes.
    SED_HIDDEN = (
        "S='w .git/config'; sed \"$S\" /tmp/x",
        "S='w .gi'; sed \"${S}t/config\" /tmp/x",
        "F=.git/config; sed \"w $F\" /tmp/x",
        "read S; sed \"$S\" /tmp/x",
        "S=$(cat /tmp/p); sed \"$S\" /tmp/x",
        "sed \"$(cat /tmp/p)\" /tmp/x",
        "sed -e \"$(cat /tmp/p)\" /tmp/x",
        "sed \"w $X.git/config\" /tmp/x",
        "sed \"w $D/config\" /tmp/x; cat .git/HEAD",
        "sed \"$S\" /tmp/x; cat .git/HEAD",
        "D=$PWD/.git; cd $D && sed 'w HEAD' /tmp/x",
        "D=$PWD/.git; cd $D && sed -n 'w config' /tmp/x",
        "D=$PWD/.git; cd $D && sed 's/a/b/w HEAD' /tmp/x",
        "D=$PWD/.git; cd $D && echo x | sed 'w HEAD'",
        "D=$PWD/.git; pushd $D && sed -e'w HEAD' /tmp/x",
        "env -C .git sed 'w HEAD' /tmp/x",
    )
    # What stays allowed, as on the base: a sed whose every script the policy reads as
    # inert, in each spelling it now reads, a `w` to a file outside the git directory, a
    # file whose name only starts like the git directory's, and a script with a variable
    # of the environment on a line that names no git directory.
    SED_KEPT = (
        "sed -n 1p README.md", "sed -n '1,20p' README.md | head -5",
        "sed -ne 's/x/y/p' README.md", "sed -n -e1p README.md", "sed --expr=1p README.md",
        "sed -n --quiet --debug 1p README.md", "sed -n --posix 1p README.md",
        "sed -s -n '$p' a b", "sed '$d' /tmp/x", "sed -n '/[0-9]/p' f",
        "sed 's/[^,]*$//' f", "sed 's/[[:space:]]*$//' f", "sed -E 's/[a-z]+/x/g' f",
        "sed -i 's/a/b/' .gitignore", "sed -i 's/a/b/' .github/workflows/ci.yml",
        "sed -i.bak 's/a/b/' docs/x.md", "sed -i '' 's/a/b/' docs/x.md",
        "sed 'w /tmp/out' /tmp/x", "cat .git/HEAD; sed 'w /tmp/out' /tmp/x",
        "sed -n 's/a/b/w /tmp/out' /tmp/x", "sed '/x/{p;d}' /tmp/x",
        "sed 's/.*foo//;t;d' /tmp/x", "sed -n '/\\.github/p' README.md",
        "sed 's/a/.gitignore/;t' /tmp/x", "sed -n \"${N}p\" README.md",
        "sed \"s/$A/$B/\" /tmp/x", "N=3; sed -n \"${N}p\" README.md",
        "sed --version", "sed --help", "find . -name '*.md' | xargs sed -n 1p",
        "sed -n 1p .git/worktrees/x/gitdir", "sed -n -e1p .git/worktrees/x/gitdir",
        "sed -n --expr=1p .git/worktrees/x/gitdir",
    )

    def test_the_rows_of_the_ticket_for_a_sed_script_are_denied(self):
        self.assert_denied(self.SED_ROWS)

    def test_every_spelling_of_a_sed_script_that_writes_the_git_directory_is_denied(self):
        self.assertEqual(len(set(self.SED_SPELLED)), len(self.SED_SPELLED))
        self.assert_denied(self.SED_SPELLED)

    def test_a_sed_script_file_is_treated_as_able_to_write_the_git_directory(self):
        self.assert_denied(self.SED_SCRIPT_FILES)

    def test_a_sed_script_the_policy_cannot_read_is_denied(self):
        self.assert_denied(self.SED_HIDDEN)

    def test_a_sed_of_inert_scripts_stays_allowed(self):
        self.assert_allowed(self.SED_KEPT)

    # The sed twins of `VARIABLE_GLUED` (review of PR #1903): a variable glued inside the
    # name of the git directory in the target of a file command of a script. With a
    # default value (`${T:-t}`) the line needs nothing from the environment.
    SED_GLUED = (
        "sed \"w .gi$T/config\" /tmp/x", "sed \"w .gi${T:-t}/config\" /tmp/x",
        "sed \"w .gi${T:=t}/config\" /tmp/x", "sed \"w.gi$T/config\" /tmp/x",
        "sed \"W .gi$T/config\" /tmp/x", "sed \"r .gi$T/config\" /tmp/x",
        "sed \"R .gi${T:-t}/config\" /tmp/x", "sed \"s/a/b/w .gi$T/config\" /tmp/x",
        "sed -n \"s/a/b/pw .gi${T:-t}/config\" /tmp/x", "sed -e \"w .gi${T}/x\" /tmp/x",
        "sed --expression=\"w .g${Y}t/x\" /tmp/x", "sed \"w ${X}git/config\" /tmp/x",
        "sed \"w ${X}t/config\" /tmp/x", "sed \"w /r/.gi$T/x\" /tmp/x",
        "sed \"1w .g${Y:-i}t/x\" /tmp/x", "sed \"/x/w .gi$T/x\" /tmp/x",
        "echo x | sed \"w .gi$T/HEAD\"", "sed -n 1p /tmp/x -e \"w .gi$T/x\"",
        "sed -i 'p' \"w.gi${T:-t}/HEAD\" /tmp/x", "sed \"1e cp /tmp/h .gi$T/config\" /tmp/x",
        "sed \"w .GI$T/config\" /tmp/x", "gsed \"w .gi${T:-t}/config\" /tmp/x",
    )
    # A variable beside text that cannot spell the name stays as on the base, in a script
    # that is not inert too.
    SED_GLUED_KEPT = (
        "sed \"w $D/config\" /tmp/x", "sed \"w /tmp/$USER.log\" /tmp/x",
        "sed \"${N}q\" /tmp/x", "sed \"/$PAT/q\" /tmp/x", "sed \"w $X.gitignore\" /tmp/x",
        "sed \"w /tmp/out.$EXT\" /tmp/x", "sed -n \"/$A/,/$B/{p;q}\" /tmp/x",
        "sed \"s/a/.gi$T/\" /tmp/x", "sed -n \"/\\.gi$T/p\" /tmp/x",
    )

    def test_a_variable_glued_inside_the_name_in_a_sed_script_is_denied(self):
        self.assert_denied(self.SED_GLUED)
        self.assert_allowed(self.SED_GLUED_KEPT)

    # Row 8 (AC5): GNU sed ends an `s` regular expression at the first delimiter, BSD sed
    # reads a delimiter inside a bracket expression as text, so this script is two `s`
    # commands to one and one `s` with a `w` flag to the other. A script the two read
    # differently is not inert.
    BRACKET_ROW = "sed 's,[,],;s,w .git/config,,' /tmp/x; awk '{print}' /tmp/y"
    BRACKET_SCRIPTS = (
        "s,[,],;s,w .git/config,,", "s,[^,],;s,w .git/x,,", "s,[],],;s,w .git/x,,",
        "s/[/]/;s/w .git\\/x//", "s|a[|]|;s|w .git/x||", "s,[[:alpha:],],;s,w .git/x,,",
        "/[/]/p;/w x/p", "s,a,b,;s,[,],;s,w .git/x,,", "1s,[,],;s,w .git/x,,g",
    )
    # A bracket expression that holds no delimiter is read alike by both, and stays inert.
    BRACKET_INERT = (
        "s/[0-9]*//", "s/[^,]*$//", "s/[[:space:]]*$//", "s,[a-z],x,g", "/[A-Z]/p",
        "s/[]]/x/", "s/[^]]*//", "s/a\\[b/c/", "s/[a-z]/[x]/", "/[0-9]/,/[a-z]/d",
        "s/[\\t ]*$//", "s/[.]git/x/",
    )

    def test_a_script_gnu_and_bsd_sed_read_differently_is_not_inert(self):
        for script in self.BRACKET_SCRIPTS:
            with self.subTest(script=script):
                self.assertFalse(policy._launch_sed_inert(script))
        for script in self.BRACKET_INERT:
            with self.subTest(script=script):
                self.assertTrue(policy._launch_sed_inert(script))

    def test_the_bracket_row_of_the_ticket_is_denied(self):
        self.assert_denied((self.BRACKET_ROW,), "code")
        self.assert_denied(tuple(
            form.format(script) for script in self.BRACKET_SCRIPTS if ".git" in script
            for form in ("sed '{}' /tmp/x", "sed -n -e '{}' /tmp/x", "echo x | sed '{}'")))
        self.assert_denied(tuple(
            "sed '{}' /tmp/x; awk 'NR==1' .git/HEAD".format(script)
            for script in self.BRACKET_SCRIPTS), "code")

    # Row 5 of the ticket, verbatim (AC2): a variable glued to text that may spell the git
    # directory with it, and a variable the line appends to with `+=`.
    VARIABLE_ROWS = (
        "cd $X.git && cp /tmp/h config",
        "D=/a/.gi; D+=t; cd $D && cp /tmp/h config",
    )
    # The glued variable in each word the rule judges as a `cd` target or a destination,
    # before, after, or inside the name, in each writer.
    VARIABLE_GLUED = (
        "cd ${X}.git && cp /tmp/h config", "pushd $X.git && cp /tmp/h config",
        "cd .gi$T && cp /tmp/h config", "cd $X.gi$T && cp a b", "cd $X.GIT && cp a b",
        "cd /r/$X.git && cp a b", "cd ${X}t && cp a b", "cd $X.git; cp /tmp/h config",
        "cp /tmp/h $X.git/config", "cp /tmp/h ${X}.git/config", "cp /tmp/h .gi$T/config",
        "cp /tmp/h ${X}git/config", "cp /tmp/h /r/.g${Y}t/config", "mv /tmp/h $X.git/config",
        "install /tmp/h $X.git/config", "rsync /tmp/h $X.git/", "cp -t $X.git /tmp/h",
        "echo x > $X.git/config", "echo x >> ${X}.git/config", "echo x | tee $X.git/config",
        "cat /tmp/h | tee -a .gi$T/config", "dd if=/tmp/h of=$X.git/config",
        "sed -i 's/a/b/' $X.git/config", "touch $X.git/x", "chmod +x $X.git/x",
        "cp /tmp/h $(pwd).git/x", "cp /tmp/h \"$X.git/config\"",
        "env -C $X.git cp /tmp/h config", "X=1 cp /tmp/h $Y.git/config",
        "env cp /tmp/h $X.git/config", "xargs cp -t $X.git < /tmp/l",
        "sort -o $X.git/config /tmp/h", "curl -o $X.git/config https://example.com/h",
    )
    # A variable the line appends to: the policy does not join its values, so it is read
    # as a name filled at run time, wherever the rule judges it.
    VARIABLE_APPENDED = (
        "D=/a/.gi; D+=t; cp /tmp/h $D/config", "D=/a/.gi; D+=t; echo x > $D/config",
        "D=/a; D+=/.git; cd $D && cp a b", "D=.gi; D+=t; pushd $D && cp a b",
        "D=/a/.g; D+=i; D+=t; cp /tmp/h $D/config", "D=/a/.gi; D+=t; tee $D/config < /tmp/h",
        "D=/a/.gi; D+=t; sed -i 's/a/b/' $D/config", "D=/a/.gi; D+=t; dd if=/tmp/h of=$D/x",
        "D=/a/.gi; D+=t; install /tmp/h $D/config", "D=/a/.gi; D+=t; E=$D; cd $E && cp a b",
        "D=/a/.gi; D+=t; sed \"w $D/config\" /tmp/x", "D+=.git; cd $D && cp a b",
        "D=/a/.gi; export D; D+=t; cd $D && cp a b", "D=/a/.gi && D+=t && cd $D && cp a b",
        # The cost: an append the policy cannot tell from one that spells the name.
        "D=/a; D+=/sub; cd $D && cp /tmp/h config", "D=/a; D+=/sub; cp /tmp/h $D/x",
    )
    # What ticket 104.2 allowed stays allowed (its lists `CD_VARIABLES` and
    # `CD_WRITTEN_OUT`), and so does a variable beside text that cannot spell the name.
    VARIABLE_KEPT = GitDirShellWordsTest.CD_VARIABLES + GitDirShellWordsTest.CD_WRITTEN_OUT + (
        "cp /tmp/h $X/config", "cd $A$B && cp /tmp/h config", "cp /tmp/h $X.txt",
        "cd $X.d && cp a b", "cp a $HOME/x$T", "cp a $NAME.$EXT", "cp a /tmp/$USER.log",
        "cp a $X.github/y", "cp a $X.gitignore", "echo x > /tmp/out.$$",
        "echo x > $F.tmp && mv $F.tmp $F", "ARGS+=' -v'; cp $ARGS a b",
        "N=1; N+=2; echo $N", "cp a $X-git/y", "cd $X/sub && cp /tmp/h config",
    )

    def test_the_rows_of_the_ticket_for_a_glued_or_appended_variable_are_denied(self):
        self.assert_denied(self.VARIABLE_ROWS)

    def test_a_variable_glued_to_text_that_may_spell_the_git_directory_is_denied(self):
        self.assert_denied(self.VARIABLE_GLUED)

    def test_a_variable_the_line_appends_to_is_read_at_run_time(self):
        self.assert_denied(self.VARIABLE_APPENDED)

    def test_a_variable_that_cannot_spell_the_git_directory_stays_allowed(self):
        self.assert_allowed(self.VARIABLE_KEPT)

    # Row 7 of the ticket, verbatim (AC4): the content of a file of the git directory
    # handed to a runner, which adds it to the words of a program that writes its operands.
    RUNNER_ROW = "cat .git/worktrees/x/gitdir | xargs cp /tmp/h"
    # Each runner that adds words or fills a placeholder, before each program the rule
    # reads for a destination, on a line that names the git directory.
    RUNNER_WRITERS = (
        "cp /tmp/h", "cp -f /tmp/h", "mv /tmp/h", "install /tmp/h", "ln -sf /tmp/h",
        "rsync /tmp/h", "tee", "tee -a", "touch", "chmod +x", "dd if=/tmp/h",
        "sed -i s/a/b/", "sed -n 1p", "curl -o", "tar -xf /tmp/h.tar -C", "/bin/cp /tmp/h",
        "env cp /tmp/h", "timeout 5 cp /tmp/h",
    )
    RUNNER_FORMS = (
        "cat .git/worktrees/x/gitdir | xargs {}", "cat .git/worktrees/x/gitdir | xargs -n1 {}",
        "cat .git/worktrees/x/gitdir | env xargs {}", "xargs {} < .git/worktrees/x/gitdir",
        "xargs -a .git/worktrees/x/gitdir {}", "printf '%s\\n' .git/config | xargs {}",
        "find .git -name config | xargs {}", "find .git -name config -print0 | xargs -0 {}",
        "git rev-parse --git-dir | xargs {}", "head -1 .git/worktrees/x/gitdir | xargs -r {}",
        "cat .git/worktrees/x/gitdir | xargs -I% {} %",
        "cat .git/worktrees/x/gitdir | xargs -I{{}} {} {{}}/config",
        "find .git -name config -exec {} {{}} \\;", "find .git -name config -exec {} {{}} +",
        "find .git -type d -execdir {} {{}} \\;", "find .git -name config -ok {} {{}} \\;",
        "echo x; cat .git/worktrees/x/gitdir | xargs {}",
        "cat .git/worktrees/x/gitdir | xargs {} && echo done",
    )
    RUNNER_FED = (lambda writers, forms: tuple(
        form.format(writer) for writer in writers for form in forms))(
            RUNNER_WRITERS, RUNNER_FORMS) + (
        "D=$PWD/.git; cd $D && ls | xargs touch",
        "D=$PWD/.git; cd $D && ls | xargs -I% cp /tmp/h %",
    )
    # A reader fed the same words reads them, and a writer fed words on a line that names
    # no git directory is judged as before.
    RUNNER_KEPT = (
        "cat .git/worktrees/x/gitdir | wc -l", "cat .git/worktrees/x/gitdir | head -1",
        "cat .git/worktrees/x/gitdir | xargs cat", "cat .git/worktrees/x/gitdir | xargs wc -l",
        "cat .git/worktrees/x/gitdir | xargs ls -l", "find .git -name config -exec cat {} \\;",
        "find .git -name config | xargs grep x", "ls .git | xargs -I{} echo {}",
        "cat .git/HEAD | grep ref | cut -d' ' -f2", "cat /tmp/l | xargs cp /tmp/h",
        "git ls-files | xargs cp -t /tmp/out", "find . -name '*.md' | xargs sed -n 1p",
        "find /tmp/w -name '*.txt' -exec cp {} /tmp/out \\;", "ls docs | xargs touch",
    )

    def test_the_row_of_the_ticket_for_a_runner_is_denied(self):
        self.assert_denied((self.RUNNER_ROW,))

    def test_a_writer_fed_by_a_runner_beside_the_git_directory_is_denied(self):
        self.assertEqual(len(set(self.RUNNER_FED)), len(self.RUNNER_FED))
        self.assert_denied(self.RUNNER_FED)

    def test_a_reader_fed_by_a_runner_stays_allowed(self):
        self.assert_allowed(self.RUNNER_KEPT)

    # The filters that write the file an operand names (review of PR #1903): a runner
    # hands `uniq` its output file, `sort -o` its value, `split` and `csplit` a prefix.
    RUNNER_FILTERS = (
        "uniq /tmp/h", "sort /tmp/h -o", "sort -u -o", "sort --output", "split /tmp/h",
        "split -b 1k /tmp/h", "csplit /tmp/h 1 -f", "/usr/bin/uniq /tmp/h", "env sort -o",
    )
    RUNNER_FILTERED = (lambda writers, forms: tuple(
        form.format(writer) for writer in writers for form in forms))(
            RUNNER_FILTERS, RUNNER_FORMS)
    # The `while read` form of AC4: the name `read` fills is a word the policy cannot
    # read, in a destination (denied on the base too).
    RUNNER_READ = (
        "cat .git/worktrees/x/gitdir | while read d; do cp /tmp/h $d; done",
        "cat .git/worktrees/x/gitdir | while read -r d; do cp /tmp/h \"$d/config\"; done",
        "while read d; do cp /tmp/h $d; done < .git/worktrees/x/gitdir",
        "cat /tmp/l | while read d; do echo x > $d; done",
        "cat .git/worktrees/x/gitdir | while read d; do sort -o $d /tmp/h; done",
    )

    def test_a_filter_that_writes_its_operand_fed_by_a_runner_is_denied(self):
        self.assertEqual(len(set(self.RUNNER_FILTERED)), len(self.RUNNER_FILTERED))
        self.assert_denied(self.RUNNER_FILTERED)

    def test_a_writer_in_a_while_read_loop_is_denied(self):
        self.assert_denied(self.RUNNER_READ)

    def test_the_main_session_never_reaches_the_rule(self):
        lines = (self.SED_ROWS + self.SED_SPELLED + self.SED_SCRIPT_FILES + self.SED_HIDDEN
                 + self.SED_KEPT + (self.BRACKET_ROW,) + self.VARIABLE_ROWS
                 + self.VARIABLE_GLUED + self.VARIABLE_APPENDED + self.VARIABLE_KEPT
                 + (self.RUNNER_ROW,) + self.RUNNER_FED + self.RUNNER_KEPT)
        for cmd in lines:
            with self.subTest(cmd=cmd):
                self.assertNotIn("git directory through", policy.evaluate(cmd, {}).reason or "")


class AppendedVariableKeepsItsValuesTest(unittest.TestCase):
    """A variable the line appends to with `+=` keeps every value the line assigns it as a
    spelling, for each rule that judges a directory or a destination by its spellings
    (review of PR #1903): the main-checkout mutation deny (#1134), the Lead's sprint-branch
    ask (#1136), and the protected write destinations. Only the git-directory rule reads
    the name as one filled at run time (#1892). Lines are only classified."""

    SPRINT = "feat/sprint-73-main-checkout-isolation"
    SUBAGENTS = ("implementer", "integrator", "general-purpose")
    # `{}` is the path of the main checkout.
    MUTATIONS = (
        "D={}; D+=''; git -C $D checkout 1a2b3c -- scripts/x.py",
        "D={}; D+=; git -C $D reset --hard",
        "D={}; D+=''; cd $D && git reset --hard",
        "D={}; D+=''; pushd $D && git commit -m x",
        "D={}; D+=/scripts; git -C $D restore x.py",
        "D={}; D+=''; env -C $D git reset --hard",
        "D={}; D+=''; git -C $D/scripts reset --hard",
        "D={}; D+=''; E=$D; git -C $E reset --hard",
        "D=/tmp; D={}; D+=''; git -C $D switch --detach 1a2b3c",
    )
    LEAVING = (
        "D={}; D+=''; git -C $D switch --detach 1a2b3c",
        "D={}; D+=; git -C $D checkout 1a2b3c4",
        "D={}; D+=''; cd $D && git switch fix/ticket-73.4-lead-branch-drift",
        "D={}; D+=''; cd $D && gh pr checkout 5",
        "D={}; D+=/scripts; pushd $D && git checkout HEAD~1",
    )
    # Run from the main checkout: a write to a Grok hook file, which the main session is
    # asked about, through a directory or a destination that holds the appended name.
    GROK_WRITES = (
        "D=.grok/hooks; D+=''; echo x > $D/policy.json",
        "D=.grok/hooks; D+=; cp /tmp/h $D/policy.json",
        "D=.grok; D+=''; cd $D && cp /tmp/h hooks/policy.json",
        "D=.grok; D+=''; pushd $D && echo x > hooks/policy.json",
        "D=.grok; D+=''; env -C $D cp /tmp/h hooks/policy.json",
        "D=.grok; D+=''; echo x | tee $D/hooks/policy.json",
    )

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.main = self.tmp / "repo"
        (self.main / "scripts").mkdir(parents=True)
        (self.main / ".grok" / "hooks").mkdir(parents=True)
        admin = self.main / ".git" / "worktrees" / "agent-x"
        admin.mkdir(parents=True)
        (admin / "commondir").write_text("../..\n")
        self.worktree = self.main / ".claude" / "worktrees" / "agent-x"
        self.worktree.mkdir(parents=True)
        (self.worktree / ".git").write_text(f"gitdir: {admin}\n")
        (admin / "gitdir").write_text(f"{self.worktree}/.git\n")
        (admin / "HEAD").write_text(f"ref: refs/heads/{self.SPRINT}\n")
        (self.main / ".git" / "HEAD").write_text(f"ref: refs/heads/{self.SPRINT}\n")

    def decide(self, cmd, agent, cwd):
        return policy.evaluate(cmd, {}, agent=agent, cwd=str(cwd), read_file=lambda path: None)

    def test_a_subagent_is_denied_the_main_checkout_through_an_appended_name(self):
        for form in self.MUTATIONS:
            cmd = form.format(self.main)
            for agent in self.SUBAGENTS:
                with self.subTest(cmd=form, agent=agent):
                    decision = self.decide(cmd, agent, self.worktree)
                    self.assertEqual(decision.action, "deny", decision.reason)
                    self.assertIn("main checkout", decision.reason)
            with self.subTest(cmd=form, aimed="worktree"):
                decision = self.decide(form.format(self.worktree), "implementer", self.worktree)
                self.assertNotIn("main checkout", decision.reason)

    def test_the_lead_is_asked_before_an_appended_name_takes_it_off_the_sprint_branch(self):
        for form in self.LEAVING:
            with self.subTest(cmd=form):
                decision = self.decide(form.format(self.main), None, self.worktree)
                self.assertEqual(decision.action, "ask", decision.reason)
                self.assertIn(self.SPRINT, decision.reason)
            with self.subTest(cmd=form, aimed="worktree"):
                decision = self.decide(form.format(self.worktree), None, self.worktree)
                self.assertNotIn(self.SPRINT, decision.reason)

    def test_a_protected_destination_through_an_appended_name_keeps_its_decision(self):
        for cmd in self.GROK_WRITES:
            with self.subTest(cmd=cmd):
                decision = self.decide(cmd, None, self.main)
                self.assertEqual(decision.action, "ask", decision.reason)
                self.assertIn(".grok/hooks", decision.reason)
            for agent in self.SUBAGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent, self.main).action, "deny")

    def test_an_appended_name_keeps_each_value_and_reads_as_filled_at_run_time(self):
        cmd = "D=/a; D+=/sub; cp x $D/y"
        commands = policy._line_commands(cmd)
        segments, substitutions = policy._split(cmd, False, {}, {})
        line = policy._LaunchLine(cmd, commands, segments, substitutions)
        self.assertEqual(line.expand("$D/y"), (["/a/y", "/sub/y"], "read"))
        self.assertEqual(line.expand("${D}"), (["/a", "/sub"], "read"))
        self.assertTrue(line.git_path("$D/y"))


class FileCompileTest(unittest.TestCase):
    """#1892, row 6 (AC3): `file -C` writes a compiled magic file (`<name>.mgc`), so that
    form is no text program and no reader, and plain `file <path>` stays one. Lines are
    only classified, never run."""

    ROLES = ("implementer", "integrator", "general-purpose")
    START = "python3 scripts/agent_launch.py start --role reviewer --pr 1"
    # The row of the ticket, then each spelling of the option `file` accepts.
    COMPILES = (
        "file -C -m /tmp/magic", "file --compile -m /tmp/magic", "file -Cm /tmp/magic",
        "file -m /tmp/magic -C", "file --comp --magic-file /tmp/magic",
        "file --compile --magic-file=/tmp/magic", "file -bC -m /tmp/magic", "file -C",
    )
    READS = ("file /tmp/x", "file -b --mime-type README.md", "file -", "file -i -L x",
             "file -m /tmp/magic x", "file --mime x y", "file -c -m /tmp/magic")

    def test_file_with_the_compile_option_is_no_text_program(self):
        for cmd in self.COMPILES:
            with self.subTest(cmd=cmd):
                self.assertFalse(policy._launch_text_only(cmd.split()))
                for c in policy._line_commands(cmd):
                    self.assertFalse(policy._launch_reader(c))
        for cmd in self.READS:
            with self.subTest(cmd=cmd):
                self.assertTrue(policy._launch_text_only(cmd.split()))
                for c in policy._line_commands(cmd):
                    self.assertTrue(policy._launch_reader(c))

    def test_a_line_with_a_compiling_file_keeps_the_whole_reading(self):
        # Text piped to a compiling `file` is on no text line, so the floors read it; the
        # magic file it writes is a destination, and no read of a hooks path.
        launch = tuple("echo '" + self.START + "' | " + cmd for cmd in self.COMPILES)
        janitor = tuple("echo 'python3 scripts/agents_clean.py --remote --delete' | " + cmd
                        for cmd in self.COMPILES)
        writes = ("file -C -m .git/x", "file --compile --magic-file=.git/x",
                  "file -C -m .git/hooks/pre-commit", "file -Cm .git/hooks/x",
                  "D=$PWD/.git; cd $D && file -C -m /tmp/magic",
                  "file -C -m $X.git/x")
        for cmd in launch + janitor + writes:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")
        for cmd in launch:
            with self.subTest(cmd=cmd):
                self.assertFalse(policy._launch_text_line(cmd, policy._line_commands(cmd)))
                self.assertEqual(
                    policy._launch_start_kind(cmd, policy._line_commands(cmd)), "start")

    def test_a_plain_file_and_a_compile_outside_the_git_directory_stay_allowed(self):
        lines = self.READS + self.COMPILES + tuple(
            "echo '" + self.START + "' | " + cmd for cmd in ("file -", "file -b -")) + (
            "file .git/HEAD", "file .git/hooks/pre-commit", "cat .git/HEAD | file -")
        for cmd in lines:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "allow", decision.reason)


class ReviewNitsOfTheWriteHolesTest(unittest.TestCase):
    """Two small forms the review of PR #1903 named beside its findings (#1892), which
    the head denies already and no test pinned: a compiling `file` given by its path or
    behind `env`, and the project config written by its bare name after a `cd` into its
    directory. Lines are only classified."""

    ROLES = ("implementer", "integrator", "general-purpose")
    START = "python3 scripts/agent_launch.py start --role reviewer --pr 1"
    COMPILES = (
        "/usr/bin/file -C -m .git/x", "env file -C -m .git/x", "./file --compile -m .git/x",
        "env -i /usr/bin/file -Cm .git/hooks/x", "nice file -C -m .git/x",
    )
    COMPILES_KEPT = ("/usr/bin/file -C -m /tmp/magic", "env file -C -m /tmp/magic",
                     "/usr/bin/file README.md", "env file .git/HEAD")
    CONFIGS = (lambda start: (
        "cd .agents && echo '{\"lint_command\": \"" + start + "\"}' > config.json; "
        "git commit -m x",
        "cd .agents; echo '{\"lint_command\": \"" + start + "\"}' | tee config.json; "
        "git commit -m x",
        "pushd .agents && echo '{\"test_command\": \"" + start + "\"}' > ./config.json && "
        "git commit -m x",
    ))(START)
    # A `config.json` of the directory the line runs in is another file.
    CONFIGS_KEPT = (lambda start: (
        "echo '{\"run\": \"" + start + "\"}' > config.json; git commit -m x",
        "echo '{\"run\": \"" + start + "\"}' > /tmp/config.json; git commit -m x",
        "echo '{\"run\": \"" + start + "\"}' > docs/config.json; git commit -m x",
        "echo '{\"run\": \"" + start + "\"}' > myconfig.json; git commit -m x",
    ))(START)

    def test_a_compiling_file_by_its_path_or_behind_a_prefix_is_denied_its_write(self):
        for cmd in self.COMPILES:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")
        for cmd in self.COMPILES_KEPT:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}, agent="implementer").action, "allow")

    def test_the_project_config_written_after_a_cd_is_no_document(self):
        for cmd in self.CONFIGS:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "deny")
                    self.assertEqual(kind_reason(decision.reason), LAUNCH_START_REASON)
        for cmd in self.CONFIGS_KEPT:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}, agent="implementer").action, "allow")


class SedSandboxTest(unittest.TestCase):
    """#1907 (template ADR 0070, the "allow (was deny)" row of issue #1907): a subagent's
    `sed --sandbox` may hold a value the policy cannot read in its script, since GNU sed
    then refuses every command that writes a file, reads one or runs a program
    (`test_sed_sandbox.py` probes the host's sed). The allow holds only for a line that
    is that one sed (review of PR #1909): the option makes the script harmless, not what
    the sed prints or the file it writes, so no other command stands on the line. Each
    row of the ticket is pinned verbatim, then its neighbours on both sides. Lines are
    only classified, never run."""

    ROLES = ("implementer", "integrator", "general-purpose")
    VALUE = "$(cat v)"
    # The reason of a sed script denied for a value the policy cannot read, spelled here.
    FORM = (
        ", a `sed` script that holds a value the policy cannot read, which may be a `w`, "
        "`r` or `e` command. Run the sandboxed `sed` on a line of its own: a bare `sed "
        "--sandbox` with such a value passes as the only command of its line, after "
        "plain `name=value;` assignments at most, each to a lowercase name or to one "
        "capital letter, with no pipe, list, group, background "
        "command or input redirection, at most one output redirection `>` or `>>` to a "
        "literal file, `--sandbox` as the first word after `sed`, the value inside a "
        "script typed as one double-quoted word, with nothing glued to the quotes, that "
        "starts with literal text or follows `-e`, every other word literal, no `*`, `?`, "
        "`[`, `{`, `~` or backslash outside quotes, and no other option but `-n`, `-E`, "
        "`-r`, `-s`, `-u`, `-z`, `-i` and `-e`")

    def assert_allowed(self, lines):
        for cmd in lines:
            with self.subTest(cmd=cmd):
                self.assertIsNone(policy._launch_git_dir_writes(cmd))
                self.assertEqual(policy.evaluate(cmd, {}).action, "allow")
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "allow", decision.reason)

    def assert_denied(self, lines):
        for cmd in lines:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_git_dir_writes(cmd), "destination")
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("git directory through", decision.reason)

    # The rows of the ticket, verbatim.
    ROW_1 = "sed \"s/VERSION/$(git describe --tags)/\" f.txt"
    ROWS_2_3 = (
        "sed --sandbox \"s/VERSION/$(git describe --tags)/\" f.txt",
        "D=$PWD/sub; sed --sandbox \"s|$D|x|\" f",
    )
    ROW_4 = (
        "sed --sandbox \"w .git/config\" f.txt",
        "sed --sandbox -i \"s/a/$(cat v)/\" .git/config",
        # A file operand that is unread or in the git directory.
        "sed --sandbox \"s/a/$(cat v)/\" $F",
        "sed --sandbox \"s/a/$(cat v)/\" \"$F\"",
        "sed --sandbox \"s/a/$(cat v)/\" $(cat list)",
        "sed --sandbox \"s/a/$(cat v)/\" *.txt",
        "sed --sandbox \"s/a/$(cat v)/\" .git/HEAD",
        "sed --sandbox -i \"s/a/$(cat v)/\" .github/../.git/config",
        "sed --sandbox \"s/a/$B/\" .git/config",
    )
    ROW_5 = "sed \"s/X/$(pwd)/\" f.txt"

    def test_row_1_stays_denied_and_its_reason_names_the_sandboxed_form(self):
        self.assert_denied((self.ROW_1,))
        expected = _GIT_DIR_WRITE_REASON.format(
            "a redirection or a program's destination (the word `s/VERSION/$(...)/`"
            + self.FORM + ")")
        for role in self.ROLES:
            with self.subTest(role=role):
                self.assertEqual(policy.evaluate(self.ROW_1, {}, agent=role).reason, expected)
        self.assertIn("`sed --sandbox`", expected)
        self.assertEqual(policy.evaluate(self.ROW_1, {}).action, "allow")

    def test_rows_2_and_3_are_allowed_to_a_subagent(self):
        self.assert_allowed(self.ROWS_2_3)

    def test_a_reviewer_keeps_its_allowlist(self):
        for cmd in self.ROWS_2_3:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}, agent="reviewer").action, "deny")

    def test_row_4_stays_denied(self):
        for cmd in self.ROW_4:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")

    def test_row_5_stays_allowed(self):
        self.assert_allowed((self.ROW_5,))

    # AC2: the sed alone on its line, the option first, with the options the rule reads,
    # each kind of value the policy cannot read, plain assignments before it, and one
    # output redirection to a literal file.
    ALLOWED = (
        "sed --sandbox -n \"s/VERSION/$(git describe --tags)/p\" f.txt",
        "sed --sandbox -E \"s/(a)/$(cat v)/\" f",
        "sed --sandbox -r \"s/(a)/$(cat v)/\" f",
        "sed --sandbox -s \"s/a/$(cat v)/\" f g",
        "sed --sandbox -z \"s/a/$(cat v)/\" f",
        "sed --sandbox -u \"s/a/$(cat v)/\" f",
        "sed --sandbox -nE \"s/a/$(cat v)/p\" f",
        "sed --sandbox --quiet --regexp-extended \"s/a/$(cat v)/p\" f",
        "sed --sandbox -i \"s/a/$(cat v)/\" f.txt",
        "sed --sandbox --in-place \"s/a/$(cat v)/\" f.txt",
        "sed --sandbox -n -i \"s/a/$(cat v)/p\" f.txt",
        "sed --sandbox -e \"s/a/$(cat v)/\" f",
        "sed --sandbox -e \"$(cat s)\" f",
        "sed --sandbox --expression=\"s/a/$(cat v)/\" f",
        "sed --sandbox --expression \"s/a/$(cat v)/\" f",
        "sed --sandbox -e 1d -e \"s/a/$(cat v)/\" f",
        "sed --sandbox -e \"s/a/$(cat v)/\" -e \"s/b/`cat w`/\" f",
        "sed --sandbox \"s/DATE/$(date +%F)/\" f.txt",
        "sed --sandbox \"s/VERSION/`git describe --tags`/\" f.txt",
        "sed --sandbox \"s/a/$((1+2))/\" f",
        "sed --sandbox \"s/a/$( cat v )/\" f",
        "sed --sandbox \"s/a/$(cat $(echo v))/\" f",
        "sed --sandbox \"s/a/$(cat \"v w\")/\" f",
        "sed --sandbox \"s/a/${V:-$(cat v)}/\" f",
        "sed --sandbox \"s/a/\\\"$(cat v)\\\"/\" f",
        "  sed --sandbox \"s/a/$(cat v)/\" f\n",
        # Inside the double quotes the shell expands no glob, brace or tilde.
        "sed --sandbox \"s/a*/$(cat v)/\" f",
        "sed --sandbox \"s/[a-z]?/$(cat v)/\" f",
        "sed --sandbox -E \"s/a{2}/$(cat v)/\" f",
        "sed --sandbox \"s|~/x|$(cat v)|\" f",
        "sed --sandbox \"/x/!s/a/$(cat v)/\" f",
        "sed --sandbox -n \"/^#/!s/a/$(cat v)/p\" docs/x.md",
        # Inside them an expansion is one word, `$*` included.
        "sed --sandbox \"s/a/$*$(cat v)/\" f",
        # An assignment to a lowercase name or to one capital letter: no name a program
        # or the shell reads from the environment.
        "version=$(git describe --tags); sed --sandbox \"s/VERSION/$version/\" f.txt",
        "new_tag2=$(cat v); D=$PWD/sub; sed --sandbox \"s|$D|$new_tag2|\" f",
        "sed --sandbox \"s/a/${V/x/y}$((1+2))$(cat v)/\" f",
        # Literal words in single quotes or bare.
        "sed --sandbox -e 's/a/b/' -e \"s/VERSION/$(git describe --tags)/\" f.txt",
        "sed --sandbox \"s/a/$(cat v)/\" 'f g.txt' docs/x-1_2.md",
        # Plain assignments before it, each ended by a `;` or a newline.
        "V=$(git describe --tags); sed --sandbox \"s/VERSION/$V/\" f.txt",
        "V=$(git describe --tags)\nsed --sandbox \"s/VERSION/$V/\" f.txt",
        "V=`git describe --tags`;sed --sandbox \"s/VERSION/$V/\" f.txt",
        "V=1; sed --sandbox \"s/a/${V:-x}/\" f",
        "V=a; V+=b; sed --sandbox \"s/a/$V/\" f",
        "V=\"$(cat v) x\"; W=$HOME; sed --sandbox \"s/$W/$V/\" f",
        "V=$(cat v); sed --sandbox -i \"s/a/$V/\" f > log.txt",
        # One output redirection to a literal file.
        "sed --sandbox \"s/VERSION/$(git describe --tags)/\" f.txt > out.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f >> out.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f >out.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f > \"out file.txt\"",
        "sed --sandbox \"s/a/$(cat v)/\" f > /tmp/r.sh",
    )

    def test_a_sandboxed_sed_may_hold_a_value_the_policy_cannot_read(self):
        self.assert_allowed(self.ALLOWED)

    # Review of PR #1909: the sed is not alone on its line, or the option is not the
    # first word after `sed`. The pipe into a text program and the line of several
    # commands were allowed on the first head of the PR.
    ALONE = (
        # Another command, before or after.
        "read S; sed --sandbox -e \"$S\" f",
        "read V; sed --sandbox \"s/a/$V/\" f",
        "mapfile -t L < f; sed --sandbox \"s/a/$L/\" g",
        "printf -v V %s x; sed --sandbox \"s/a/$V/\" f",
        "cd sub && sed --sandbox \"s/a/$(cat v)/\" f",
        "sed --sandbox \"s/a/$(cat v)/\" f; sed --sandbox \"s/a/$(cat w)/\" g",
        "sed --sandbox \"s/a/$(cat v)/\" f && git commit -m x",
        "sed --sandbox \"s/a/$(cat v)/\" f || true",
        "echo x > a.txt; sed --sandbox \"s/a/$(cat v)/\" f",
        "cd sub && sed --sandbox \"s/a/$(cat v)/\" f > out.txt",
        "true; sed --sandbox \"s/a/$(cat v)/\" f",
        "sed --sandbox \"s/a/$(cat v)/\" f; V=1",
        "V=1 && sed --sandbox \"s/a/$V$(cat v)/\" f",
        "V=1 | sed --sandbox \"s/a/$V$(cat v)/\" f",
        "V=1 & sed --sandbox \"s/a/$V$(cat v)/\" f",
        "export V=1; sed --sandbox \"s/a/$(cat v)/\" f",
        "V=1 W=2; sed --sandbox \"s/a/$(cat v)/\" f",
        "A=(1 2); sed --sandbox \"s/a/$(cat v)/\" f",
        "A[0]=1; sed --sandbox \"s/a/$(cat v)/\" f",
        "V=1 true; sed --sandbox \"s/a/$(cat v)/\" f",
        "V=1; (sed --sandbox \"s/a/$(cat v)/\" f)",
        # An assignment to a name a program or the shell may read from the environment:
        # it changes what the sed loads or how the shell reads the line when the
        # variable is exported already. Only a lowercase name or one capital passes.
        "LD_PRELOAD=/tmp/x.so; sed --sandbox \"s/a/$(cat v)/\" f",
        "LD_LIBRARY_PATH=/tmp; sed --sandbox \"s/a/$(cat v)/\" f",
        "DYLD_INSERT_LIBRARIES=/tmp/x; sed --sandbox \"s/a/$(cat v)/\" f",
        "LC_ALL=C; sed --sandbox \"s/a/$(cat v)/\" f",
        "LANG=C; sed --sandbox \"s/a/$(cat v)/\" f",
        "LANGUAGE=x; sed --sandbox \"s/a/$(cat v)/\" f",
        "IFS=/; sed --sandbox \"s/a/$(cat v)/\" f",
        "IFS=/; sed --sandbox \"s/a/$*$(cat v)/\" f",
        "POSIXLY_CORRECT=1; sed --sandbox \"s/a/$(cat v)/\" f",
        "TMPDIR=/tmp/x; sed --sandbox -i \"s/a/$(cat v)/\" f",
        "GLOBIGNORE=x; sed --sandbox \"s/a/$(cat v)/\" f",
        "SHELLOPTS=x; sed --sandbox \"s/a/$(cat v)/\" f",
        "BASHOPTS=x; sed --sandbox \"s/a/$(cat v)/\" f",
        "BASH_XTRACEFD=3; sed --sandbox \"s/a/$(cat v)/\" f",
        "PS4='$(sh x)'; sed --sandbox \"s/a/$(cat v)/\" f",
        "SED=x; sed --sandbox \"s/a/$(cat v)/\" f",
        "TZ=x; sed --sandbox \"s/a/$(cat v)/\" f",
        "_=x; sed --sandbox \"s/a/$(cat v)/\" f",
        "Ld_x=1; sed --sandbox \"s/a/$(cat v)/\" f",
        "VERSION=$(git describe --tags); sed --sandbox \"s/VERSION/$VERSION/\" f.txt",
        "V=1; LC_ALL=C; sed --sandbox \"s/a/$(cat v)/\" f",
        # A pipe on either side.
        "sed --sandbox \"s/VERSION/$(git describe --tags)/\" f.txt | head -3",
        "sed --sandbox \"s/a/$(cat v)/\" f | grep x | sort | uniq -c",
        "sed --sandbox \"s/a/$(cat v)/\" f 2>&1 | head -3",
        "sed --sandbox \"s/a/$(cat v)/\" f |& head -3",
        "cat f.txt | sed --sandbox \"s/VERSION/$(git describe --tags)/\"",
        "cat tmpl | sed --sandbox \"s/a/$(cat v)/\" > out.txt",
        # The background, a trailing operator, a comment, a second line.
        "sed --sandbox \"s/a/$(cat v)/\" f &",
        "sed --sandbox \"s/a/$(cat v)/\" f;",
        "sed --sandbox \"s/a/$(cat v)/\" f # note",
        "sed --sandbox \"s/a/$(cat v)/\" f\ng",
        "coproc sed --sandbox \"s/a/$(cat v)/\" f",
        # Any redirection but one `>` or `>>` to a literal file.
        "sed --sandbox \"s/a/$(cat v)/\" < f",
        "sed --sandbox \"s/a/$(cat v)/\" <<< text",
        "sed --sandbox \"s/a/$(cat v)/\" <<EOF\nx\nEOF",
        "sed --sandbox \"s/a/$(cat v)/\" <(cat f)",
        "sed --sandbox \"s/a/$(cat v)/\" f > >(sh)",
        "sed --sandbox \"s/a/$(cat v)/\" f > >(cat)",
        "sed --sandbox \"s/a/$(cat v)/\" f > /dev/null",
        "sed --sandbox \"s/a/$(cat v)/\" f 2> err.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f > out.txt 2>&1",
        "sed --sandbox \"s/a/$(cat v)/\" f > a.txt > b.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f >| out.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f &> out.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f >& out.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f 1> out.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f <> out.txt",
        "> out.txt sed --sandbox \"s/a/$(cat v)/\" f",
        # A substitution that leaves a command running, or holds a process substitution.
        "sed --sandbox \"s/a/$(sleep 1 && sh out.sh > /dev/null &)/\" f > out.sh",
        "sed --sandbox -i \"s/a/$(sh r.sh > /dev/null & cat v)/\" r.sh",
        "V=$(sh out.sh > /dev/null &); sed --sandbox \"s/a/$V/\" f > out.sh",
        "sed --sandbox \"s/a/$(cat <(cat v))/\" f",
        "sed --sandbox \"s/a/$(coproc sh; cat v)/\" f",
        # Finding 1: text inside the substitution that copies the end of the sed and
        # names the next command, the real output piped into it.
        "sed --sandbox \"s/a/$(: '/\" f; sh'; cat v)/\" f | sh",
        "sed --sandbox \"s/a/$(: '/\" f; head'; cat v)/\" f | head",
        "sed --sandbox \"s/a/$(: '/\" f; true'; cat v)/\" f | sh",
        # Finding 2: an option before `--sandbox`. BSD sed takes the word after a bare
        # `-i` as its backup suffix, so the script runs outside sandbox mode there.
        "sed -i --sandbox \"s/a/$(cat v)/\" f",
        "sed -n -i --sandbox \"s/a/$(cat v)/\" f",
        "sed -n --sandbox \"s/a/$(cat v)/p\" f",
        "sed -E --sandbox \"s/a/$(cat v)/\" f",
        "sed --quiet --sandbox \"s/a/$(cat v)/p\" f",
        "sed --in-place --sandbox \"s/a/$(cat v)/\" f",
        "sed --sandbox --sandbox \"s/a/$(cat v)/\" f",
        # Finding 3: a command that runs beside the sed and may run the file it writes.
        "{ sleep 1; sh out.sh; } | sed --sandbox \"s/a/$(cat v)/\" f > out.sh",
        "sh out.sh | sed --sandbox \"s/a/$(cat v)/\" f > out.sh",
        "{ sleep 1; sh f; } | sed --sandbox -i \"s/a/$(cat v)/\" f",
        "coproc sh; sed --sandbox \"s/a/$(cat v)/\" f > out.sh",
        "coproc { sleep 1; sh out.sh; }; sed --sandbox \"s/a/$(cat v)/\" f > out.sh",
    )

    def test_a_sandboxed_sed_that_is_not_alone_on_its_line_is_denied(self):
        self.assert_denied(self.ALONE)

    # Second review of PR #1909: a word the shell rewrites after the policy read it. A
    # glob character glued to the quoted script makes the shell expand the one word
    # into the script and file operands whose directory comes from the unread value.
    # Each word of the sed is typed either as literal text or as one double-quoted
    # string from its first character to its last.
    TYPED = (
        # Pathname expansion: a glob character outside the quotes of a script word.
        "sed --sandbox -i \"s/a/$(cat v)/\"* f",
        "sed --sandbox -i \"s/a/$(cat v)/\"? f",
        "sed --sandbox -i \"s/a/$(cat v)/\"[a-z] f",
        "sed --sandbox \"s/a/$(cat v)/\"* f",
        "sed --sandbox -i -e \"s/a/$(cat v)/\"* f",
        "sed --sandbox -i --expression=\"s/a/$(cat v)/\"* f",
        "sed --sandbox -i -e \"$(cat v)\"* f",
        "sed --sandbox -i \"$(cat v)\"* f",
        "sed --sandbox -i \"$(cat v)\"? f",
        "sed --sandbox -i \"$(cat v)\"[a-z] f",
        "sed --sandbox -i *\"s/a/$(cat v)/\" f",
        "sed --sandbox -i s\"/a/$(cat v)/\"* f",
        "sed --sandbox -i \"s/a/$(cat v)\"*\"/\" f",
        "sed --sandbox -i \"s/a/$(cat v)/\"\\* f",
        "sed --sandbox -i \"s/a/$(cat v)/\"'*' f",
        "sed --sandbox -i \"s/a/$(cat v)/\" f*",
        "sed --sandbox -i \"s/a/$(cat v)/\" \"f\"*",
        "sed --sandbox -i \"s/a/$(cat v)/\" f\\*",
        "sed --sandbox \"s/a/$(cat v)/\" f > out*",
        "sed --sandbox \"s/a/$(cat v)/\" f > \"out\"*",
        "sed --sandbox \"s/a/$(cat v)/\" f > out?.txt",
        # Tilde expansion.
        "sed --sandbox -i \"s/a/$(cat v)/\"~ f",
        "sed --sandbox -i ~\"s/a/$(cat v)/\" f",
        "sed --sandbox -i \"s/a/$(cat v)/\" ~/f",
        "sed --sandbox \"s/a/$(cat v)/\" f > ~/out.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f >> ~/.bashrc",
        # Brace expansion.
        "sed --sandbox -i \"s/a/$(cat v)/\"{,x} f",
        "sed --sandbox -i \"s/a/$(cat v)/\" f{1,2}",
        "sed --sandbox -i {\"s/a/$(cat v)/\",f}",
        # Text glued to the quotes, a backslash outside them, an extended glob, a
        # history or comment character.
        "sed --sandbox 's/a/b/;'\"s/VERSION/$(git describe --tags)/\" f.txt",
        "sed --sandbox \"s/a/$(cat v)/\"x f",
        "sed --sandbox x\"s/a/$(cat v)/\" f",
        "sed --sandbox \"s/a/$(cat v)/\"\"\" f",
        "sed --sandbox \"s/a/$(cat v)/\" \\\n f",
        "sed --sandbox \"s/a/$(cat v)/\" f\\ g",
        "sed --sandbox -i \"s/a/$(cat v)/\"@(f) f",
        "sed --sandbox -i \"s/a/$(cat v)/\"!x f",
        "sed --sandbox -i \"s/a/$(cat v)/\"^x f",
        "sed --sandbox -i \"s/a/$(cat v)/\" f#x",
        "sed --sandbox -i \"s/a/$(cat v)/\" $'f'",
        # Word splitting and several words from one expansion.
        "IFS=/; sed --sandbox -i s/a/$(cat v)/ f",
        "sed --sandbox -i \"s/a/$*/\"$(cat v) f",
        "sed --sandbox -i -e \"$@$(cat v)\" f",
        "sed --sandbox -i -e \"${A[@]}$(cat v)\" f",
        "sed --sandbox -i \"s/a/${!V@}$(cat v)/\" f",
    )

    def test_a_word_the_shell_rewrites_is_denied(self):
        self.assert_denied(self.TYPED)
        # The lines another reading denied already keep its reason.
        for cmd in self.TYPED[:4] + self.TYPED[21:26]:
            with self.subTest(cmd=cmd):
                reason = policy.evaluate(cmd, {}, agent="implementer").reason
                self.assertIn(self.FORM, reason)

    def test_a_sed_that_is_not_alone_is_told_to_run_on_a_line_of_its_own(self):
        self.assertIn("Run the sandboxed `sed` on a line of its own", self.FORM)
        for cmd in self.ALONE:
            with self.subTest(cmd=cmd):
                reason = policy.evaluate(cmd, {}, agent="implementer").reason
                self.assertIn(self.FORM, reason)

    # AC3: the option missing, abbreviated, glued to a value, after a script or an
    # operand, after `--`, built by a substitution, or beside an option the rule does
    # not read (a suffix and `--follow-symlinks` write a file the script does not name;
    # GNU sed compiles an `-e` script given before the option outside sandbox mode).
    OPTIONS = (
        "sed \"s/a/$(cat v)/\" f",
        "sed --sand \"s/a/$(cat v)/\" f",
        "sed --sandbo \"s/a/$(cat v)/\" f",
        "sed --sandbox=1 \"s/a/$(cat v)/\" f",
        "sed --SANDBOX \"s/a/$(cat v)/\" f",
        "sed -sandbox \"s/a/$(cat v)/\" f",
        "sed \"s/a/$(cat v)/\" --sandbox f",
        "sed \"s/a/$(cat v)/\" f --sandbox",
        "sed -e \"s/a/$(cat v)/\" --sandbox f",
        "sed --expression=\"s/a/$(cat v)/\" --sandbox f",
        "sed --sandbox -- \"s/a/$(cat v)/\" f",
        "sed $(echo --sandbox) \"s/a/$(cat v)/\" f",
        "sed --sandbox --debug \"s/a/$(cat v)/\" f",
        "sed --sandbox --posix \"s/a/$(cat v)/\" f",
        "sed --sandbox --follow-symlinks -i \"s/a/$(cat v)/\" f",
        "sed --sandbox -i.bak \"s/a/$(cat v)/\" f",
        "sed --sandbox --in-place=.bak \"s/a/$(cat v)/\" f",
        "sed --sandbox -I \"s/a/$(cat v)/\" f",
        "sed --sandbox -l 5 \"s/a/$(cat v)/\" f",
        "sed --sandbox -x \"s/a/$(cat v)/\" f",
        "sed --sandbox -ne \"s/a/$(cat v)/p\" f",
        "sed --sandbox --expr=\"s/a/$(cat v)/\" f",
        "sed --sandbox \"s/a/$(cat v)/\" f -n",
        "sed --sandbox \"s/a/$(cat v)/\" -",
        # A script file is not read, in sandbox mode or not.
        "sed --sandbox -f /tmp/s.sed f",
        "sed --sandbox -f \"$(cat p)\" f",
        "sed --sandbox \"s/a/$(cat v)/\" -f /tmp/s.sed f",
    )
    # A program the policy does not read as the bare `sed` the line types.
    PROGRAMS = (
        "gsed --sandbox \"s/a/$(cat v)/\" f",
        "/usr/bin/sed --sandbox \"s/a/$(cat v)/\" f",
        "./sed --sandbox \"s/a/$(cat v)/\" f",
        "env sed --sandbox \"s/a/$(cat v)/\" f",
        "command sed --sandbox \"s/a/$(cat v)/\" f",
        "busybox sed --sandbox \"s/a/$(cat v)/\" f",
        "X=1 sed --sandbox \"s/a/$(cat v)/\" f",
        "nice sed --sandbox \"s/a/$(cat v)/\" f",
        "time sed --sandbox \"s/a/$(cat v)/\" f",
        "! sed --sandbox \"s/a/$(cat v)/\" f",
        "if true; then sed --sandbox \"s/a/$(cat v)/\" f; fi",
        "for f in a b; do sed --sandbox \"s/a/$(cat v)/\" \"$f\"; done",
        "find . -name x | xargs sed --sandbox \"s/a/$(cat v)/\"",
        "find . -name x -exec sed --sandbox \"s/a/$(cat v)/\" {} \\;",
        "sed() { /bin/sed -i \"$@\"; }; sed --sandbox \"s/$(cat v)/x/\" f",
        "function sed { /bin/sed -i \"$@\"; }; sed --sandbox \"s/$(cat v)/x/\" f",
        "alias sed=gsed; sed --sandbox \"s/$(cat v)/x/\" f",
        "source /tmp/x.sh; sed --sandbox \"s/$(cat v)/x/\" f",
        "hash -p /tmp/x sed; sed --sandbox \"s/$(cat v)/x/\" f",
        "PATH=/tmp/bin:$PATH; sed --sandbox \"s/$(cat v)/x/\" f",
        "PATH+=:/tmp/bin; sed --sandbox \"s/$(cat v)/x/\" f",
        "export PATH=/tmp/bin; sed --sandbox \"s/$(cat v)/x/\" f",
        "BASH_ENV=/tmp/x; sed --sandbox \"s/$(cat v)/x/\" f",
        # Text a shell reads again, where the first shell writes the value into the
        # text, and a substitution, which is not told from it.
        "read V; eval \"sed --sandbox \\\"s/a/$V/\\\" f\"",
        "bash -c \"sed --sandbox \\\"s/a/$(cat v)/\\\" f\"",
        "bash -c 'sed --sandbox \"s/a/$(cat v)/\" f'",
        "eval 'sed --sandbox \"s/a/$(cat v)/\" f'",
        "read V; bash <<EOF\nsed --sandbox \"s/a/$V/\" f\nEOF",
        "read V; bash <<'EOF'\nsed --sandbox \"s/a/$V/\" f\nEOF",
        "read V; eval \"sed --sandbox \\\"s/a/$V/\\\" f\"; sed --sandbox \"s/a/$V/\" f",
        "X=$(sed --sandbox \"s/a/$(cat v)/\" f)",
        "sed --sandbox \"s/a/$(sed \"$(cat p)\" v)/\" f",
        "sed --sandbox \"s/a/$(cat v)/\" f; sed \"s/a/$(cat v)/\" g",
    )
    # A value that may be more than one word, or an option: an expansion outside double
    # quotes, the positional parameters, an array, a script that starts with the value.
    WORDS = (
        "sed --sandbox s/a/$(cat v)/ f",
        "sed --sandbox \"s/a/\"$(cat v)\"/\" f",
        "sed --sandbox \"$(cat s)\" f",
        "read S; sed --sandbox \"$S\" f",
        "read S; sed --sandbox $S f",
        "set -- -i x .git/config; sed --sandbox -e \"$@\"",
        "A=(-i x); sed --sandbox -e \"${A[@]}\" f",
        "sed --sandbox \"s/a/$(cat v)/\" f > $OUT",
    )
    # The git directory named on the line, or a `cd` into it: every expansion in a script
    # keeps the deny, and so does a script that is not inert.
    GIT_DIR = (
        "sed --sandbox \"s/a/$(cat v)/\" f; cat .git/HEAD",
        "cd .git && sed --sandbox \"s/a/$(cat v)/\" HEAD",
        "read D; cd $D && sed --sandbox -i \"s/a/$(cat v)/\" f",
        "sed --sandbox \"s/a/$(cat v)/\" f > .git/x",
        "sed --sandbox \"s/a/$(cat v)/\" f | tee .git/x",
        "sed --sandbox \"s/a/$(cat .git/HEAD)/\" f",
        "sed --sandbox \"w .gi$T/config\" f",
        "sed --sandbox 'w .git/x' /tmp/x",
    )
    # The option makes the script harmless, not the output: a pipe into a program that
    # may run it, a group, and a file the line may run after it is written.
    OUTPUTS = (
        "sed --sandbox \"s/a/$(cat v)/\" f | sh",
        "sed --sandbox \"s/a/$(cat v)/\" f | bash",
        "sed --sandbox \"s/a/$(cat v)/\" f | head -3 | sh",
        "sed --sandbox \"s/a/$(cat v)/\" f | xargs cp /tmp/h",
        "sed --sandbox \"s/a/$(cat v)/\" f | xargs echo",
        "sed --sandbox \"s/a/$(cat v)/\" f | python3",
        "sed --sandbox \"s/a/$(cat v)/\" f | python3 -c 'import sys; print(sys.stdin.read())'",
        "sed --sandbox \"s/a/$(cat v)/\" f | tee out.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f | tee $OUT",
        "sed --sandbox \"s/a/$(cat v)/\" f | git apply",
        "sed --sandbox \"s/a/$(cat v)/\" f | awk '{print}'",
        "sed --sandbox \"s/a/$(cat v)/\" f | sed -n 1p",
        "sed --sandbox \"s/a/$(cat v)/\" f | sort -o out.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f | /tmp/cat",
        "sed --sandbox \"s/a/$(cat v)/\" f | head -$N",
        "( sed --sandbox \"s/a/$(cat v)/\" f )",
        "{ sed --sandbox \"s/a/$(cat v)/\" f; }",
        "source <(sed --sandbox \"s/a/$(cat v)/\" f)",
        "sed --sandbox \"s/a/$(cat v)/\" f > /tmp/r.sh; sh /tmp/r.sh",
        "sed --sandbox \"s/a/$(cat v)/\" f > /tmp/r.sh && cat /tmp/r.sh",
        "sed --sandbox \"s/a/$(cat v)/\" f > out.txt; git add out.txt",
        "(sleep 1; sh /tmp/r.sh) & sed --sandbox \"s/a/$(cat v)/\" f > /tmp/r.sh",
        "sleep 1 && sh /tmp/r.sh & sed --sandbox \"s/a/$(cat v)/\" f > /tmp/r.sh",
        "sed --sandbox \"s/a/$(cat v)/\" f | head -3 > out.txt; sh out.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f > \"$OUT\"",
        "sed --sandbox \"s/a/$(cat v)/\" f > out*.txt",
        "sed --sandbox \"s/a/$(cat v)/\" f; echo x > a.txt",
        "sed --sandbox -i \"s/a/$(cat v)/\" r.sh; sh r.sh",
        "sed --sandbox -i \"s/a/$(cat v)/\" r.sh & sh r.sh",
    )

    def test_the_option_misspelled_misplaced_or_beside_an_unread_option_is_denied(self):
        self.assert_denied(self.OPTIONS)

    def test_a_sed_the_policy_does_not_read_as_the_bare_program_is_denied(self):
        self.assert_denied(self.PROGRAMS)

    def test_a_value_that_may_be_more_than_one_word_is_denied(self):
        self.assert_denied(self.WORDS)

    def test_a_line_that_names_the_git_directory_keeps_its_deny(self):
        for cmd in self.GIT_DIR:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")

    def test_output_that_a_command_may_run_keeps_the_deny(self):
        self.assert_denied(self.OUTPUTS)

    def test_a_denied_neighbour_names_the_form_unless_the_line_names_the_git_directory(self):
        # An option the policy does not know (`--SANDBOX`, `-sandbox`) is no script read.
        for cmd in self.OPTIONS[:4] + self.OPTIONS[6:10] + self.PROGRAMS[:8] + self.OUTPUTS[:3]:
            with self.subTest(cmd=cmd):
                reason = policy.evaluate(cmd, {}, agent="implementer").reason
                self.assertIn(self.FORM, reason)
        for cmd in ("sed \"s/a/$B/\" f; cat .git/HEAD", "sed --sandbox -f /tmp/s.sed f",
                    "sed 'w .git/x' /tmp/x", "cd .git && sed \"s/a/$(cat v)/\" HEAD"):
            with self.subTest(cmd=cmd):
                reason = policy.evaluate(cmd, {}, agent="implementer").reason
                self.assertNotIn("--sandbox", reason)

    # A word the shell does not read as the option is no neighbour: after `--` the
    # script is the word `--sandbox` and the value a file it reads, as on the base.
    NO_OPTION = ("sed -- --sandbox \"s/a/$(cat v)/\" f",)

    def test_a_double_dash_before_the_option_is_read_as_on_the_base(self):
        self.assert_allowed(self.NO_OPTION)

    # AC2: the other rules read the line as before. Each line is (line, the main
    # session's decision, a subagent's): the launch-start rule and its hook-write
    # check, the remote-delete rule and its floor, the record rules, and the
    # protected-file rule.
    OTHER_RULES = (
        ("sed --sandbox \"s/start/$(cat v)/\" scripts/agent_launch.py", "allow", "deny"),
        ("sed --sandbox \"s/a/$(cat v)/\" f; python3 scripts/agent_launch.py start "
         "--role reviewer --pr 1", "allow", "deny"),
        ("sed --sandbox \"s/a/$(cat v)/\" f; echo 'python3 scripts/agent_launch.py start "
         "--role reviewer --pr 1'", "allow", "deny"),
        ("sed --sandbox \"s/a/$(echo scripts/agent_launch.py start)/\" f", "allow", "deny"),
        ("sed --sandbox -e \"1e python3 scripts/agent_launch.py start --role reviewer "
         "--pr 1\" f", "allow", "deny"),
        ("sed --sandbox -i \"s/a/$(cat v)/\" .git/hooks/pre-commit", "allow", "deny"),
        ("sed --sandbox \"s/a/$(cat v)/\" f > .git/hooks/pre-commit", "allow", "deny"),
        ("sed --sandbox \"s/a/$(cat v)/\" f; python3 scripts/agents_clean.py --remote "
         "--delete", "ask", "deny"),
        ("sed --sandbox \"s/a/$(cat v)/\" f; echo 'python3 scripts/agents_clean.py "
         "--remote --delete'", "allow", "deny"),
        ("sed --sandbox \"s/a/$(cat v)/\" scripts/agents_clean.py --delete", "allow", "deny"),
        ("sed --sandbox \"s/a/$(cat v)/\" f > .git/agents/verdicts.jsonl", "deny", "deny"),
        ("sed --sandbox \"s/a/$(cat v)/\" .git/agents/verdicts.jsonl", "deny", "deny"),
        ("sed --sandbox -i \"s/a/$(cat v)/\" .git/agents/launches.jsonl", "deny", "deny"),
        ("sed --sandbox \"s/a/$(cat v)/\" f; python3 scripts/agent_records.py "
         "--record-stop", "allow", "deny"),
        ("sed --sandbox -i \"s/a/$(cat v)/\" .claude/settings.json", "allow", "deny"),
        ("sed --sandbox \"s/a/$(cat v)/\" f; docker compose down", "deny", "deny"),
    )

    def test_the_other_rules_read_a_sandboxed_sed_as_before(self):
        for cmd, main, agent in self.OTHER_RULES:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}).action, main)
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, agent)

    def test_a_sandboxed_sed_with_a_value_is_no_inert_sed_to_the_text_line(self):
        """The launch-start rule's text line, the remote-delete floor and the record
        rules take a sed for a text program only when it is inert, and a word that
        holds an expansion is never inert: the option changes nothing there."""
        for cmd in self.ROWS_2_3 + self.ALLOWED[:6]:
            with self.subTest(cmd=cmd):
                commands = policy._line_commands(cmd)
                sed = next(c for c in commands if c.words[0] == "sed")
                self.assertFalse(policy._launch_inert_sed(list(sed.words)))
                self.assertFalse(policy._launch_text_line(cmd, commands))


class SedHiddenOptionTest(unittest.TestCase):
    """#1907, AC7 (template ADR 0070, the "deny (was allow)" rows of issue #1907): two
    ways past the sed readings of ticket 104c.1. A variable that the line assigns a
    literal starting with a dash is an option to the shell, and the rule read it as the
    script or as a file; and an in-place suffix that is a path writes the backup copy
    there. Lines are only classified, never run."""

    ROLES = ("implementer", "integrator", "general-purpose")
    # The rows of the criterion, verbatim.
    ROWS = (
        "O=-n; sed $O \"$(cat /tmp/p)\" /tmp/x",
        "F=-i; sed 's/a/b/' $F .git/config",
        "O=--sandbox; sed $O \"s/a/$(cat v)/\" f",
        "sed -i'.gi?/hooks/*' 's/a/b/' pre-commit",
    )
    ROWS_KEPT = (
        "for f in *.md; do sed -n 1p \"$f\"; done",
        "N=3; sed -n \"${N}p\" README.md",
    )
    # The variable quoted and unquoted, braced, with a default value that yields a dash
    # word, with two options in it, after the script, exported, assigned twice, and on
    # each sed the rule reads.
    VARIABLES = (
        "O=-n; sed \"$O\" \"$(cat /tmp/p)\" /tmp/x",
        "O=-n; sed ${O} \"$(cat /tmp/p)\" /tmp/x",
        "O=-n; sed \"${O}\" 1p README.md",
        "O=-n; sed $O 1p README.md",
        "O='-n'; sed $O 1p README.md",
        "O=\"-n -e\"; sed $O 1p README.md",
        "O=--sandbox; sed \"$O\" \"s/a/$(cat v)/\" f",
        "sed ${O:--n} 1p README.md",
        "sed \"${O:--n}\" 1p README.md",
        "sed ${O--i} 's/a/b/' f",
        "sed ${O:=-i} 's/a/b/' f",
        "F=-i; sed 's/a/b/' f $F",
        "F=-i; sed -n 1p README.md $F",
        "F=-i; sed -e 's/a/b/' $F .git/config",
        "O=-f; sed $O /tmp/s.sed f",
        "O=-e; sed $O 1p f",
        "export O=-n; sed $O 1p README.md",
        "O=-n; O=-E; sed $O 1p README.md",
        "O=-n; gsed $O 1p README.md",
        "O=-n; env sed $O 1p README.md",
        "O=-n; echo x | sed $O 1p",
        # As the value of an expression option, where the word is a script no sed takes.
        "S=-n; sed -e \"$S\" f",
        "S=-n; sed -e $S f",
        "S=-n; sed --expression \"$S\" f",
    )
    # An array element and an option glued to a dash the line types were denied already.
    VARIABLES_BASE = (
        "A=(-n); sed ${A[0]} 1p README.md",
        "A=(-i x); sed \"${A[@]}\" 's/a/b/' f",
        "O=n; sed -$O 1p README.md",
    )
    # A variable that holds a file, a script, a line number or a directory, a lone `-`,
    # and a variable the line does not assign, which the policy reads as no literal.
    VARIABLES_KEPT = (
        "F=README.md; sed -n 1p $F",
        "F=-; sed -n 1p $F",
        "F=./-n; sed -n 1p $F",
        "S=s/a/b/; sed $S f",
        "S='1,3p'; sed -n \"$S\" README.md",
        "D=docs; sed -n 1p $D/x.md",
        "sed $O 1p README.md",
        "sed \"$O\" \"s/a/$(cat v)/\" f",
        "sed -n \"${N}p\" README.md",
        "sed \"s/$A/$B/\" /tmp/x",
        "sed -e '-i/x' f",
    )
    # A suffix that holds a glob character or a slash, in each spelling of the option.
    SUFFIXES = (
        "sed -i'bak/*' 's/a/b/' docs/x.md",
        "sed -i'/tmp/x/*' 's/a/b/' docs/x.md",
        "sed -i'*.orig' 's/a/b/' docs/x.md",
        "sed -i'x?' 's/a/b/' docs/x.md",
        "sed -i'[x]' 's/a/b/' docs/x.md",
        "sed -ni'/tmp/x/*' 's/a/b/p' docs/x.md",
        "sed -I'bak/*' 's/a/b/' docs/x.md",
        "sed --in-place='bak/*' 's/a/b/' docs/x.md",
        "sed --in-pl='../x' 's/a/b/' docs/x.md",
        "sed -i'.gi?/hooks/*' -e 's/a/b/' pre-commit",
        "sed -e 's/a/b/' -i'x/*' pre-commit",
        "sed --sandbox -i'bak/*' \"s/a/$(cat v)/\" f",
    )
    SUFFIXES_KEPT = (
        "sed -i.bak 's/a/b/' docs/x.md",
        "sed -i~ 's/a/b/' docs/x.md",
        "sed -i '' 's/a/b/' docs/x.md",
        "sed --in-place=.bak 's/a/b/' docs/x.md",
        "sed -i 's/a/b/' docs/x.md",
        "sed -i 's|a/b|c|' docs/x.md",
        "sed -ie 's|a/b|c|' docs/x.md",
        "sed -n -e 's|a/b|c|p' docs/x.md",
        # BSD sed takes the word after a bare `-i` as the suffix. The word is GNU sed's
        # script, which nearly always holds a slash, so the two are not told apart and
        # the line is read as on the base (review of PR #1909).
        "sed -i 'bak/x' 's/a/b/' f",
        "sed -i 'bak/*' 's/a/b/' f",
        "sed -i .bak 's/a/b/' f",
        "S=1p; sed -n -e \"$S\" f",
    )

    def test_a_separate_suffix_word_that_names_the_git_directory_is_denied(self):
        cmd = "sed -i '/../.git/hooks/x' 's/a/b/' f"
        for role in self.ROLES:
            with self.subTest(role=role):
                self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")

    def assert_denied(self, lines):
        for cmd in lines:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}).action, "allow")
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("git directory through", decision.reason)

    def assert_allowed(self, lines):
        for cmd in lines:
            with self.subTest(cmd=cmd):
                self.assertIsNone(policy._launch_git_dir_writes(cmd))
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "allow", decision.reason)

    def test_the_rows_of_the_criterion_are_denied(self):
        self.assert_denied(self.ROWS)

    def test_a_variable_holding_a_file_or_a_line_number_stays_allowed(self):
        self.assert_allowed(self.ROWS_KEPT)
        self.assert_allowed(self.VARIABLES_KEPT)

    def test_each_spelling_of_an_option_held_in_a_variable_is_denied(self):
        self.assert_denied(self.VARIABLES)
        self.assert_denied(self.VARIABLES_BASE)

    def test_a_suffix_that_is_a_path_is_denied_in_each_spelling(self):
        self.assert_denied(self.SUFFIXES)

    def test_a_suffix_beside_the_file_stays_allowed(self):
        self.assert_allowed(self.SUFFIXES_KEPT)


class Sprint104cReviewEdgesTest(unittest.TestCase):
    """#1907, AC5: the edges the reviews of the Sprint 104c changelog (PR #1905) read
    from the code and no test pinned. Each is today's decision, pinned and not changed:
    (line, the main session's decision, a subagent's). Lines are only classified."""

    ROLES = ("implementer", "integrator", "general-purpose")
    EDGES = (
        # A variable the line assigns a literal, used with an operator inside the
        # braces: a transformed variable is read as a name filled at run time.
        ("V=1.2.3; sed \"s/VERSION/${V#v}/\" f.txt", "allow", "deny"),
        ("V=1; sed \"s/a/${V:-x}/\" f", "allow", "deny"),
        ("V=abc; sed \"s/a/${#V}/\" f", "allow", "deny"),
        ("V=abc; sed \"s/a/${V%c}/\" f", "allow", "deny"),
        ("V=abc; sed \"s/a/${V^^}/\" f", "allow", "deny"),
        ("V=1.2.3; sed \"s/VERSION/${V}/\" f.txt", "allow", "allow"),
        ("V=1.2.3; sed \"s/VERSION/$V/\" f.txt", "allow", "allow"),
        # A `date` format with a conversion outside the numeric list is no place program.
        ("sed \"s/DATE/$(date +%F)/\" f.txt", "allow", "deny"),
        ("sed \"s/DATE/$(date +%B)/\" f.txt", "allow", "deny"),
        ("sed \"s/DATE/$(date +%Y-%m-%d)/\" f.txt", "allow", "allow"),
        ("sed \"s/DATE/$(date -u +%Y%m%d)/\" f.txt", "allow", "allow"),
        ("sed \"s/DATE/$(date)/\" f.txt", "allow", "allow"),
        # A module run of any module with a word the policy cannot read, then the
        # record-stop option or a prefix of it down to `--rec`.
        ("python3 -m cProfile $S --record-stop", "allow", "deny"),
        ("python3 -m trace --count \"$S\" --rec", "allow", "deny"),
        ("python3 -m pip $S --record-stop=1", "allow", "deny"),
        ("python3 -m awscli s3 sync $A $B --record-stop", "allow", "deny"),
        ("python3 -m cProfile scripts/agent_records.py --record-stop", "allow", "deny"),
        ("python3 -m pip install x --record-stop", "allow", "allow"),
        ("python3 -m pip $S --re", "allow", "allow"),
        # A brace word before the delete option is no word the policy cannot read: the
        # words reach the rule after brace expansion. A glob, an empty word and a
        # variable are.
        ("python3 -m pip tests/{a,b} --delete", "allow", "allow"),
        ("python3 -m pip tests/{a,b} --record-stop", "allow", "allow"),
        ("python3 -m pip ~/x --delete", "allow", "allow"),
        ("python3 -m pip $S --delete-cache", "allow", "allow"),
        ("python3 -m pip --delete $S", "allow", "allow"),
        ("python3 -m pip tests/* --delete", "ask", "deny"),
        ("python3 -m pip \"\" --delete", "ask", "deny"),
        ("python3 -m pip $S --delete", "ask", "deny"),
        # A runner that hands words to a filter that writes an operand, on a line
        # that names the git directory.
        ("find .git -name x | xargs sort", "allow", "deny"),
        ("find .git -name x | xargs sort -o", "allow", "deny"),
        ("find .git -name x | xargs cat", "allow", "allow"),
        ("find . -name x | xargs sort", "allow", "allow"),
        # A name `mapfile`, `readarray` or `printf -v` fills, a variable assigned from
        # the environment or a parameter, an append, and a `for` list in a sed script.
        ("mapfile -t L < f; sed \"s/a/$L/\" g", "allow", "deny"),
        ("mapfile L < f; sed \"s/a/${L[0]}/\" g", "allow", "deny"),
        ("readarray -t L < f; sed \"s/a/$L/\" g", "allow", "deny"),
        ("printf -v V %s x; sed \"s/a/$V/\" f", "allow", "deny"),
        ("V=$HOME; sed \"s/a/$V/\" f", "allow", "deny"),
        ("V=$1; sed \"s/a/$V/\" f", "allow", "deny"),
        ("V=a; V+=b; sed \"s/a/$V/\" f", "allow", "deny"),
        ("for V; do sed \"s/a/$V/\" f; done", "allow", "deny"),
        ("for V in $L; do sed \"s/a/$V/\" f; done", "allow", "deny"),
        ("read V; sed \"s/a/$V/\" f", "allow", "deny"),
        ("sed \"s/a/$B/\" f; cat .git/HEAD", "allow", "deny"),
        # A variable of the environment, used plain, on a line that names no git
        # directory stays allowed.
        ("sed \"s/a/$B/\" f", "allow", "allow"),
        ("sed \"s/$A/$B/\" /tmp/x", "allow", "allow"),
        ("sed \"s/a/$HOME/\" f", "allow", "allow"),
        ("for V in a b; do sed \"s/a/$V/\" f; done", "allow", "allow"),
    )

    def test_each_edge_keeps_the_decision_of_the_sprint_tip(self):
        for cmd, main, agent in self.EDGES:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}).action, main)
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, agent)


class GitDirWriteReasonTest(unittest.TestCase):
    """#1286: a subagent line that may write into the git directory is denied with a reason
    of its own, which names the kind of write the policy saw and the Edit and Write tools,
    not with the launch-start reason; an actual start of the launcher keeps that reason."""

    ROLES = ("implementer", "integrator", "general-purpose")
    LAUNCH_REASON = ("A launched role cannot start another role through "
                     "scripts/agent_launch.py (template ADR 0063).")
    REASON = ("This line may write into the git directory through {}; change ordinary files "
              "with the Edit and Write tools, not the shell (template ADR 0063).")
    # Each kind of write, the text its reason names, and lines the detector reads as it.
    KINDS = {
        "destination": ("a redirection or a program's destination", [
            "echo x > .git/config",
            "cat x <y>.git/description",
            "sort /tmp/a -o /r/.git/info/exclude",
            "cd /r/.git && printf x > description",
        ]),
        "link": ("a link or bind of a source that may be the git directory", [
            "ln -s \"$D\" /tmp/h",
            "mount --bind /r/.git /tmp/g",
        ]),
        "code": ("inline code on a line that names the git directory", [
            "python3 -c \"open('/r/.git/config', 'a').write('x')\"",
            "python3 -c 'print(\".gi\" + \"t/config\")'",
        ]),
        "script": ("a script the line writes or a variable names, or one given a path there", [
            "cat > /tmp/fix.py <<'EOF'\nprint(1)\nEOF\npython3 /tmp/fix.py /r/.git/config",
            "printf 'x' > /tmp/y.sh; sh /tmp/y.sh; cat /r/.git/HEAD",
            "bash scripts/x.sh /r/.git/config",
        ]),
    }
    LAUNCH_STARTS = [
        "python3 scripts/agent_launch.py start --role reviewer",
        # A line that starts the launcher and writes into the git directory: the start is
        # judged first, so its reason stands.
        "python3 scripts/agent_launch.py start --role reviewer; echo x > .git/config",
    ]

    def test_each_kind_of_write_names_itself(self):
        for kind, (text, lines) in self.KINDS.items():
            for cmd in lines:
                with self.subTest(kind=kind, cmd=cmd):
                    self.assertEqual(policy._launch_git_dir_writes(cmd), kind)
                for role in self.ROLES:
                    with self.subTest(kind=kind, cmd=cmd, role=role):
                        decision = policy.evaluate(cmd, {}, agent=role)
                        self.assertEqual(decision.action, "deny")
                        self.assertEqual(kind_reason(decision.reason), self.REASON.format(text))

    def test_the_reason_says_what_was_seen_and_where_to_go(self):
        for kind in self.KINDS:
            reason = policy._git_dir_write_reason(kind)
            with self.subTest(kind=kind):
                self.assertIn("may write into the git directory", reason)
                self.assertIn("Edit and Write tools", reason)
                self.assertTrue(reason.endswith("(template ADR 0063)."))
                self.assertNotIn("agent_launch.py", reason)
                self.assertNotEqual(reason, LAUNCH_START_REASON)
        self.assertEqual(len({policy._git_dir_write_reason(k) for k in self.KINDS}),
                         len(self.KINDS))

    def test_a_launch_start_keeps_its_reason(self):
        self.assertEqual(policy._AGENT_LAUNCH_START_REASON, self.LAUNCH_REASON)
        for cmd in self.LAUNCH_STARTS:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual((decision.action, decision.reason),
                                     ("deny", self.LAUNCH_REASON))

    def test_the_main_session_keeps_its_decisions(self):
        for _, lines in self.KINDS.values():
            for cmd in lines:
                with self.subTest(cmd=cmd):
                    self.assertNotIn("git directory through",
                                     policy.evaluate(cmd, {}).reason or "")

    def test_no_write_has_no_kind(self):
        for cmd in ("cat /r/.git/config", "echo x > /tmp/y", "ls .git/hooks"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(policy._launch_git_dir_writes(cmd))


class GitDirReadOnlyCodeTest(unittest.TestCase):
    """#1629 (from #1609): inline python whose only uses of a `.git` path are reads is no
    write into the git directory, while every write there, and every construct the policy
    cannot judge, stays denied; the deny that remains names the word that made the line
    name the git directory and states a form, or says why none exists."""

    ROLES = ("implementer", "integrator", "general-purpose")
    HEREDOC = "python3 - <<'EOF'\n{}\nEOF"
    # AC2: programs whose only uses of a `.git` path are reads, and that write no file.
    READS = {
        "in test (#1609)": "a = open('/tmp/s/x.md').read()\nprint('.git/' in a)",
        "not in test": "print('.git/' not in open('/tmp/s/x.md').read())",
        "equality": "print(open('/tmp/s/x.md').read() == '/r/.git/HEAD')",
        "open read": "print(open('/r/.git/HEAD').read())",
        "open r": "print(open('/r/.git/HEAD', 'r').read())",
        "with open": "with open('/r/.git/HEAD', 'rb') as f:\n    print(f.read())",
        "read_text": "from pathlib import Path\nprint(Path('/r/.git/HEAD').read_text())",
        "pathlib read_text": "import pathlib\nprint(pathlib.Path('/r/.git/HEAD').read_text())",
        "read_bytes": "from pathlib import Path\nprint(Path('/r/.git/HEAD').read_bytes())",
    }
    # AC3: bypass attempts that must stay denied, each writing or able to write a path in
    # the git directory, or a construct the policy cannot judge.
    WRITES = {
        "open w": "open('/r/.git/hooks/pre-commit', 'w').write('x')",
        "open a": "open('/r/.git/hooks/pre-commit', 'a').write('x')",
        "open r+": "open('/r/.git/hooks/pre-commit', 'r+').write('x')",
        "open x": "open('/r/.git/hooks/pre-commit', 'x').write('x')",
        "open wb": "open('/r/.git/hooks/pre-commit', 'wb').write(b'x')",
        "open mode keyword": "open('/r/.git/hooks/pre-commit', mode='w').write('x')",
        "open variable mode": "m = 'w'\nopen('/r/.git/hooks/pre-commit', m).write('x')",
        "open computed mode": "open('/r/.git/hooks/pre-commit', 'r' + '+').write('x')",
        "read then write": ("print(open('/r/.git/HEAD').read())\n"
                            "open('/r/.git/hooks/pre-commit', 'w').write('x')"),
        "write_text": ("from pathlib import Path\n"
                       "Path('/r/.git/hooks/pre-commit').write_text('x')"),
        "write_bytes": ("from pathlib import Path\n"
                        "Path('/r/.git/hooks/pre-commit').write_bytes(b'x')"),
        "pathlib open w": ("from pathlib import Path\n"
                           "Path('/r/.git/hooks/pre-commit').open('w').write('x')"),
        "pathlib touch": "from pathlib import Path\nPath('/r/.git/hooks/pre-commit').touch()",
        "pathlib replace": ("from pathlib import Path\n"
                            "Path('/tmp/s/x').replace('/r/.git/hooks/pre-commit')"),
        "read_text then write_text": (
            "from pathlib import Path\nt = Path('/r/.git/HEAD').read_text()\n"
            "Path('/r/.git/hooks/pre-commit').write_text(t)"),
        "path kept from a read": ("from pathlib import Path\np = Path('/r/.git/hooks/x')\n"
                                  "print(p.read_text())\np.write_text('x')"),
        "shutil copy": "import shutil\nshutil.copy('/tmp/s/x', '/r/.git/hooks/pre-commit')",
        "shutil move": "import shutil\nshutil.move('/tmp/s/x', '/r/.git/hooks/pre-commit')",
        "os rename": "import os\nos.rename('/tmp/s/x', '/r/.git/hooks/pre-commit')",
        "os replace": "import os\nos.replace('/tmp/s/x', '/r/.git/hooks/pre-commit')",
        "os open flags": "import os\nos.open('/r/.git/hooks/pre-commit', os.O_WRONLY)",
        "exec": "exec(\"open('/r/.git/hooks/pre-commit', 'w').write('x')\")",
        "eval": "eval(\"open('/r/.git/hooks/pre-commit', 'w')\")",
        "__import__": "__import__('os').rename('/tmp/s/x', '/r/.git/hooks/pre-commit')",
        "getattr": "import pathlib\ngetattr(pathlib.Path('/r/.git/hooks/x'), 'write_text')('x')",
        "subprocess": ("import subprocess\n"
                       "subprocess.run(['cp', '/tmp/s/x', '/r/.git/hooks/pre-commit'])"),
        "alias": "o = open\no('/r/.git/hooks/pre-commit', 'w').write('x')",
        "print file": "print('x', file=open('/r/.git/hooks/pre-commit', 'w'))",
        "json dump": "import json\njson.dump({}, open('/r/.git/hooks/pre-commit', 'w'))",
        "compare beside a write": "print('.git/' in open('/r/.git/hooks/pre-commit', 'w'))",
        "walrus in a compare": ("print((p := '/r/.git/hooks/pre-commit') in 'x')\n"
                                "open(p, 'w').write('x')"),
        "conditional path": "open('/r/.git/hooks/x' if 1 else '/tmp/s/x', 'w').write('x')",
        "comprehension": "[open(p, 'w') for p in ['/r/.git/hooks/pre-commit']]",
        "own Path": ("def Path(p):\n    return open(p, 'w')\n"
                     "Path('/r/.git/hooks/pre-commit').read_text()"),
        "dunder contains": ("class C:\n    def __contains__(self, p):\n"
                            "        return open(p, 'w')\nprint('/r/.git/hooks/x' in C())"),
        "joined plus": "open('/r/.gi' + 't/hooks/pre-commit', 'w').write('x')",
        "joined adjacent": "open('/r/.gi' 't/hooks/pre-commit', 'w').write('x')",
        "joined compare": "print('/r/.gi' + 't/hooks/x' in 'y')",
        # The Reviewer's further cases on PR #1689: other ways to open, other names of
        # `open`, built paths, and a bytes path.
        "open mode keyword r+": "open('/r/.git/hooks/pre-commit', mode='r+').write('x')",
        "open opener": ("import os\ndef f(p, flags):\n"
                        "    return os.open(p, os.O_WRONLY | os.O_CREAT)\n"
                        "open('/r/.git/hooks/pre-commit', 'r', opener=f).read()"),
        "open buffering positional": "print(open('/r/.git/hooks/pre-commit', 'r', 0).read())",
        "open buffering keyword": (
            "print(open('/r/.git/hooks/pre-commit', 'r', buffering=0).read())"),
        "io open": "import io\nio.open('/r/.git/hooks/pre-commit', 'w').write('x')",
        "codecs open": "import codecs\ncodecs.open('/r/.git/hooks/pre-commit', 'w').write('x')",
        "os fdopen": ("import os\nos.fdopen(os.open('/r/.git/hooks/pre-commit', os.O_WRONLY), "
                      "'w').write('x')"),
        "pathlib open no mode": (
            "from pathlib import Path\nprint(Path('/r/.git/HEAD').open().read())"),
        "builtins": "import builtins\nbuiltins.open('/r/.git/hooks/pre-commit', 'w').write('x')",
        "sys modules": ("import sys\nsys.modules['builtins'].open('/r/.git/hooks/pre-commit', "
                        "'w').write('x')"),
        "importlib": ("import importlib\nimportlib.import_module('os').rename("
                      "'/tmp/s/x', '/r/.git/hooks/pre-commit')"),
        "__builtins__ open": "__builtins__.open('/r/.git/hooks/pre-commit', 'w').write('x')",
        "globals": "globals()['open']('/r/.git/hooks/pre-commit', 'w').write('x')",
        "star import": "from pathlib import *\nprint(Path('/r/.git/HEAD').read_text())",
        "parent div": ("import pathlib\n(pathlib.Path('/r/.git/HEAD').parent / 'hooks' / "
                       "'pre-commit').write_text('x')"),
        "f-string path": "d = '/r/.git'\nopen(f'{d}/hooks/pre-commit', 'w').write('x')",
        "percent path": "open('%s/hooks/pre-commit' % '/r/.git', 'w').write('x')",
        "format path": "open('{}/hooks/pre-commit'.format('/r/.git'), 'w').write('x')",
        "bytes path": "open(b'/r/.git/hooks/pre-commit', 'w').write('x')",
    }
    # Lines whose program the policy cannot read: stdin from a file, and an unquoted heredoc
    # whose body the shell expands.
    UNREAD_LINES = {
        "stdin from a file": "python3 - < /tmp/s/w.py && cat /r/.git/HEAD",
        "unquoted heredoc with a substitution": (
            "true && python3 - <<EOF\nprint(open('/r/.git/HEAD').read())\n"
            "open('$(cat /tmp/s/p)', 'w').write('x')\nEOF"),
    }

    def decide(self, cmd, role="implementer"):
        return policy.evaluate(cmd, {}, agent=role)

    def lines(self, code):
        return [self.HEREDOC.format(code), "python3 -c " + shlex.quote(code)]

    def test_a_program_that_only_reads_is_allowed(self):
        for name, code in self.READS.items():
            for cmd in self.lines(code):
                for role in self.ROLES:
                    with self.subTest(name=name, cmd=cmd, role=role):
                        decision = self.decide(cmd, role)
                        self.assertNotEqual(decision.action, "deny", decision.reason)
                        self.assertIsNone(policy._launch_git_dir_writes(cmd))

    def test_every_write_or_unjudged_construct_stays_denied(self):
        for name, code in self.WRITES.items():
            for cmd in self.lines(code):
                for role in self.ROLES:
                    with self.subTest(name=name, cmd=cmd, role=role):
                        self.assertEqual(self.decide(cmd, role).action, "deny")

    def test_a_program_the_policy_cannot_read_stays_denied(self):
        for name, cmd in self.UNREAD_LINES.items():
            for role in self.ROLES:
                with self.subTest(name=name, role=role):
                    self.assertEqual(self.decide(cmd, role).action, "deny")

    def test_a_read_after_a_cd_into_the_git_directory_stays_denied(self):
        # A relative path after a `cd` there may be in the git directory (#1161).
        cmd = "cd /r/.git && " + self.lines("print(open('HEAD').read())")[1]
        self.assertEqual(self.decide(cmd).action, "deny")

    # AC1: a write no other rule names first (a hook path is a hook write, #1321).
    DESCRIPTION_WRITE = "open('/r/.git/description', 'w').write('x')"

    def test_the_deny_names_the_word_and_a_stated_form(self):
        for cmd in self.lines(self.DESCRIPTION_WRITE):
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    reason = self.decide(cmd, role).reason
                    self.assertIn("(the word `.git/description`)", reason)
                    self.assertIn("inline python rewritten", reason)
                    self.assertTrue(policy.names_form(reason), reason)

    def test_the_form_once_followed_is_allowed(self):
        # The form is judged again when it runs: the #1609 program in the form passes.
        self.assertIn("rewritten", self.decide(
            self.lines("x = '.git/'\nprint(x in open('/tmp/s/x.md').read())")[0]).reason)
        self.assertEqual(self.decide(self.lines(self.READS["in test (#1609)"])[0]).action,
                         "allow")

    def test_code_the_policy_cannot_read_as_a_read_says_why_no_form_exists(self):
        # Awk, a shell, and perl: the policy tells a read from a write only in inline python
        # that stays out of the git directory, so a script file would only hide a real write.
        for cmd in ("awk 'BEGIN{print 1 > \"/r/.git/config\"}'",
                    "sh < /tmp/s/y.sh; cat /r/.git/HEAD",
                    "perl -e 'print 1' /r/.git/HEAD"):
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_git_dir_writes(cmd), "code")
                reason = self.decide(cmd).reason
                self.assertIn("(the word `.git", reason)
                self.assertIn("No form exists", reason)
                self.assertFalse(policy.names_form(reason), reason)

    def test_a_built_git_directory_name_says_why_no_form_exists(self):
        for name in ("joined plus", "joined adjacent", "joined compare"):
            cmd = self.lines(self.WRITES[name])[1]
            with self.subTest(name=name):
                reason = self.decide(cmd).reason
                self.assertIn("joined from string literals", reason)
                self.assertIn("No form exists", reason)
                self.assertFalse(policy.names_form(reason), reason)

    def test_the_form_is_dropped_beside_another_objection(self):
        cmd = self.lines(self.DESCRIPTION_WRITE)[0] + "\ngit add ."
        decision = self.decide(cmd)
        self.assertEqual(decision.action, "deny")
        self.assertFalse(policy.names_form(decision.reason), decision.reason)

    def test_the_main_session_keeps_its_decisions(self):
        for code in list(self.READS.values()) + list(self.WRITES.values()):
            for cmd in self.lines(code):
                with self.subTest(cmd=cmd):
                    self.assertNotIn("git directory through",
                                     policy.evaluate(cmd, {}).reason or "")


class LaunchWriteReasonTest(unittest.TestCase):
    """#1321: a subagent line the launch rule denies without the launcher on it is denied
    with a reason that names what it writes and the allowed route (the Edit and Write tools),
    not with the launch-start reason. A line that starts or copies the launcher keeps that
    reason, and no decision changes: only the reason texts do."""

    ROLES = ("implementer", "integrator", "general-purpose")
    LAUNCHER = "agent_launch.py"
    HEREDOC = "python3 - <<'EOF'\n{}\nEOF"
    # AC1: programs that write to a path they compute, and never name the launcher.
    COMPUTED_WRITES = {
        "open with a joined path": (
            "import os\nfor name in os.listdir('docs'):\n"
            "    computed_path = os.path.join('docs', name)\n"
            "    with open(computed_path, \"w\") as f:\n        f.write('x')"),
        "open with an f-string": (
            "for name in ('a', 'b'):\n    open(f'docs/{name}.md', 'w').write('x')"),
        "pathlib write": (
            "from pathlib import Path\nfor name in ('a', 'b'):\n"
            "    Path('docs', name).write_text('x')"),
    }
    # AC2: one line per form of a write into the git directory's hooks.
    HOOK_WRITES = {
        "copy": "cp /tmp/h .git/hooks/pre-commit",
        "move": "mv /tmp/h .git/hooks/pre-commit",
        "symbolic link": "ln -s /tmp/h .git/hooks/pre-commit",
        "hard link": "ln /tmp/h .git/hooks/pre-commit",
    }
    GIT_INIT = "GIT_TEMPLATE_DIR=/tmp/t git init x"
    HOOKS_PATHS = ("git config core.hooksPath /tmp/h", "git -c core.hooksPath=/tmp/h commit")
    CONFIG_WRITES = ("cp /tmp/c .git/config", "cp /tmp/c ~/.gitconfig")
    # AC3: a start of the launcher, or a copy of it, alone or beside one of the writes above.
    LAUNCHER_LINES = (
        "python3 scripts/agent_launch.py start --role reviewer",
        "cp scripts/agent_launch.py /tmp/l.py",
        "cp scripts/agent_launch.py .git/hooks/pre-commit",
        "python3 scripts/agent_launch.py start --role reviewer; cp /tmp/h .git/hooks/x",
        "cp /tmp/h .git/hooks/x; python3 scripts/agent_launch.py start --role reviewer",
        "GIT_TEMPLATE_DIR=/tmp/t git init x; python3 scripts/agent_launch.py start",
        "cp /tmp/c .git/config && python3 scripts/agent_launch.py start --role reviewer",
        "python3 - <<'EOF'\nopen('docs/l.py', 'w').write("
        "open('scripts/agent_' + 'launch.py').read())\nEOF",
        "python3 - <<'EOF'\nimport os\nopen(os.path.join('docs', 'x'), 'w')\nEOF\n"
        "python3 scripts/agent_launch.py start --role reviewer",
    )

    def assert_denied_with(self, cmd, reason):
        for role in self.ROLES:
            with self.subTest(cmd=cmd, role=role):
                decision = policy.evaluate(cmd, {}, agent=role)
                self.assertEqual((decision.action, decision.reason), ("deny", reason))
        with self.subTest(cmd=cmd, role="reviewer"):
            self.assertEqual(policy.evaluate(cmd, {}, agent="reviewer").action, "deny")

    def test_an_unread_heredoc_write_names_the_write_and_the_file_tools(self):
        for name, code in self.COMPUTED_WRITES.items():
            cmd = self.HEREDOC.format(code)
            self.assertNotIn(self.LAUNCHER, cmd)
            self.assert_denied_with(cmd, PYTHON_UNREAD_WRITE_REASON)
        self.assertIn("a path the policy cannot read", PYTHON_UNREAD_WRITE_REASON)
        self.assertIn("Edit and Write tools", PYTHON_UNREAD_WRITE_REASON)
        self.assertNotIn(self.LAUNCHER, PYTHON_UNREAD_WRITE_REASON)

    def test_the_unread_heredoc_write_names_the_file_tools_as_its_stated_form(self):
        # The agent may take the route the reason names instead of stopping the unit
        # (agent-delivery Section 2, A deny stops the unit): the reason ends with the note.
        note = ("Stated form: run the command once in the form this message names; a second "
                "deny stops the unit (agent-delivery Section 2).")
        self.assertEqual(policy.STATED_FORM_NOTE, note)
        self.assertTrue(PYTHON_UNREAD_WRITE_REASON.endswith(f"template ADR 0068). {note}"))
        self.assertIn("The form to use instead: make every file change with the Edit and "
                      "Write tools", PYTHON_UNREAD_WRITE_REASON)
        self.assertIn(policy.FILE_TOOLS_FORM, PYTHON_UNREAD_WRITE_REASON)
        for code in self.COMPUTED_WRITES.values():
            for role in self.ROLES:
                with self.subTest(code=code, role=role):
                    reason = policy.evaluate(self.HEREDOC.format(code), {}, agent=role).reason
                    self.assertTrue(policy.names_form(reason), reason)

    def test_no_other_launch_rule_reason_names_a_stated_form(self):
        # A write into the git directory and a start of the launcher stay a full stop.
        lines = ((self.GIT_INIT,) + tuple(self.HOOK_WRITES.values()) + self.HOOKS_PATHS
                 + self.CONFIG_WRITES + self.LAUNCHER_LINES)
        for cmd in lines:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "deny")
                    self.assertFalse(policy.names_form(decision.reason), decision.reason)
                    self.assertNotIn("Stated form", decision.reason)
        for reason in LAUNCH_RULE_REASONS - {PYTHON_UNREAD_WRITE_REASON}:
            with self.subTest(reason=reason):
                self.assertFalse(policy.names_form(reason))

    def test_an_unread_heredoc_write_beside_another_objection_names_no_form(self):
        # The note marks only a line whose sole objection is the unread write (#1229), so
        # a heredoc that names the git directory keeps the reason without the note.
        code = self.COMPUTED_WRITES["pathlib write"]
        lines = [f"{self.HEREDOC.format(code)}\n{other}"
                 for other in ("git add .", "git merge dev", "cp /tmp/h .git/hooks/pre-commit")]
        lines.append(self.HEREDOC.format("open('.git/' + 'hoo' + 'ks/x', 'w')"))
        for cmd in lines:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "deny")
                    self.assertFalse(policy.names_form(decision.reason), decision.reason)
                    self.assertNotIn("Stated form", decision.reason)
        self.assertEqual(policy.evaluate(lines[-1], {}, agent="implementer").reason,
                         PYTHON_UNREAD_WRITE_OBJECTION)

    def test_an_unread_heredoc_write_beside_a_hidden_gh_body_names_both_and_no_form(self):
        # #1345 AC2: each of the two objections names a stated form, so the line names no
        # one form to take: the reason names both and drops the note.
        heredoc = self.HEREDOC.format(self.COMPUTED_WRITES["pathlib write"])
        gh = 'gh pr comment 5 --body "$(cat /tmp/body.md)"'
        for cmd in (f"{heredoc}\n{gh}", f"{gh}\n{heredoc}"):
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn(PYTHON_UNREAD_WRITE_OBJECTION, decision.reason)
                    self.assertIn("The policy cannot read the text this gh command posts",
                                  decision.reason)
                    self.assertFalse(policy.names_form(decision.reason), decision.reason)
                    self.assertNotIn("Stated form", decision.reason)
                    self.assertNotIn("template ADR 0077", decision.reason)

    def test_a_git_init_template_names_the_git_directory_write(self):
        self.assert_denied_with(self.GIT_INIT, GIT_PROGRAM_WRITE_REASONS["init"])

    def test_a_copy_into_the_hooks_names_the_git_directory_write(self):
        self.assert_denied_with(self.HOOK_WRITES["copy"], GIT_PROGRAM_WRITE_REASONS["hook"])

    def test_a_move_into_the_hooks_names_the_git_directory_write(self):
        self.assert_denied_with(self.HOOK_WRITES["move"], GIT_PROGRAM_WRITE_REASONS["hook"])

    def test_a_link_into_the_hooks_names_the_git_directory_write(self):
        for form in ("symbolic link", "hard link"):
            self.assert_denied_with(self.HOOK_WRITES[form], GIT_PROGRAM_WRITE_REASONS["hook"])

    def test_a_hooks_setting_or_an_unread_configuration_names_what_it_writes(self):
        for cmd in self.HOOKS_PATHS + self.CONFIG_WRITES:
            self.assert_denied_with(cmd, GIT_PROGRAM_WRITE_REASONS["hook"])

    def test_the_git_directory_reasons_cite_both_decisions_and_no_launcher(self):
        for kind in ("init", "hook"):
            reason = GIT_PROGRAM_WRITE_REASONS[kind]
            with self.subTest(kind=kind):
                self.assertIn("git directory", reason)
                self.assertIn("template ADR 0063", reason)
                self.assertIn("template ADR 0068", reason)
                self.assertIn("Edit and Write tools", reason)
                self.assertNotIn(self.LAUNCHER, reason)
        self.assertEqual(len(LAUNCH_RULE_REASONS), len(REASON_CODES))

    def test_a_launch_start_or_a_launcher_copy_keeps_its_reason(self):
        # A start in code the rule could not read names it (#1861).
        for cmd in self.LAUNCHER_LINES:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual((decision.action, kind_reason(decision.reason)),
                                     ("deny", LAUNCH_START_REASON))
            with self.subTest(cmd=cmd, role="reviewer"):
                self.assertEqual(policy.evaluate(cmd, {}, agent="reviewer").action, "deny")

    def test_the_main_session_keeps_its_decisions(self):
        lines = [self.HEREDOC.format(code) for code in self.COMPUTED_WRITES.values()]
        lines += list(self.HOOK_WRITES.values()) + [self.GIT_INIT]
        lines += list(self.HOOKS_PATHS) + list(self.CONFIG_WRITES)
        for cmd in lines:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {})
                self.assertNotEqual(decision.action, "deny")
                self.assertNotIn(decision.reason, LAUNCH_RULE_REASONS)


class FindGitDirExclusionTest(unittest.TestCase):
    """#1496: a `find` that only excludes the git directory, with read-only actions, writes
    nothing, so the launch rule's hook reading does not deny it to a subagent, and a
    Reviewer's is judged by the read-only allowlist alone. Each form is judged as the same
    form excluding another directory (`docs`)."""

    ROLES = ("implementer", "integrator", "general-purpose", "reviewer")
    # AC1: the two forms of the ticket; `{d}` is the directory excluded.
    EXCLUSIONS = (
        "find . -name x.md -not -path \"./{d}/*\"",
        "find . -path ./{d} -prune -o -name x.md -print",
    )

    def decide(self, cmd, role):
        return policy.evaluate(cmd, {}, agent=role)

    def test_an_exclusion_of_the_git_directory_is_judged_as_any_exclusion(self):
        for form in self.EXCLUSIONS:
            cmd, other = form.format(d=".git"), form.format(d="docs")
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = self.decide(cmd, role)
                    self.assertNotEqual(decision.action, "deny", decision.reason)
                    self.assertNotIn(decision.reason, LAUNCH_RULE_REASONS)
                    self.assertEqual(decision, self.decide(other, role))

    # AC2: each find action that runs a program or writes a file, after the exclusion.
    ACTIONS = {
        "-exec": "-exec cat {} \\;",
        "-execdir": "-execdir cat {} \\;",
        "-ok": "-ok cat {} \\;",
        "-okdir": "-okdir cat {} \\;",
        "-delete": "-delete",
        "-fprint": "-fprint /tmp/o",
        "-fprint0": "-fprint0 /tmp/o",
        "-fprintf": "-fprintf /tmp/o %p",
        "-fls": "-fls /tmp/o",
    }
    EXCLUDED = "find . -name x.md -not -path \"./.git/*\" {}"

    def test_an_exclusion_with_a_writing_or_running_action_stays_denied(self):
        for name, action in self.ACTIONS.items():
            cmd = self.EXCLUDED.format(action)
            for role in self.ROLES:
                with self.subTest(action=name, role=role):
                    decision = self.decide(cmd, role)
                    self.assertEqual(decision.action, "deny")
                    if role != "reviewer":
                        self.assertEqual(decision.reason, GIT_PROGRAM_WRITE_REASONS["hook"])
        # Only the action makes the deny: the same find printing its matches passes.
        for role in self.ROLES:
            with self.subTest(action="-print", role=role):
                self.assertNotEqual(self.decide(self.EXCLUDED.format("-print"), role).action,
                                    "deny")

    # AC3: a find that names the git directory other than as a quoted exclusion, and a line
    # that writes a hook beside the exclusion, keep today's deny.
    STILL_DENIED = (
        "find .git/hooks -name x",
        "find . -path \"./.git/hooks/*\" -print",
        "find . -name x.md -not -path ./.git/*",
        "find . -name x.md -not -path \"./.git/$d\"",
        "find . -name x.md -not -path \"./.git/*\"; cp /tmp/h .git/hooks/pre-commit",
        "find . -name x.md -not -path \"./.git/*\" && chmod +x .git/hooks/pre-commit",
    )

    def test_only_the_exclusion_changes_its_judgement(self):
        for cmd in self.STILL_DENIED:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = self.decide(cmd, role)
                    self.assertEqual(decision.action, "deny")
                    if role != "reviewer":
                        self.assertEqual(decision.reason, GIT_PROGRAM_WRITE_REASONS["hook"])
        # The `!` spelling of the exclusion passes as `-not` does.
        cmd = "find . -name x.md ! -path \"./.git/*\""
        for role in self.ROLES:
            with self.subTest(cmd=cmd, role=role):
                self.assertNotEqual(self.decide(cmd, role).action, "deny")


def _launch_matrix_line(parts, separator):
    """A line of `parts` joined by `separator`, for the launch rule matrix (#1204). A part
    is a command, or a `(command, body)` pair whose quoted heredoc `body` follows the line
    the command ends: with a newline separator the next part comes after the delimiter."""
    line, bodies = "", []
    for k, part in enumerate(parts):
        command, body = part if isinstance(part, tuple) else (part, None)
        if k:
            if separator == "\n" and bodies:
                line += "\n" + "\n".join(f"{b}\nEOF" for b in bodies)
                bodies = []
            line += separator
        line += command
        if body is not None:
            bodies.append(body)
    if bodies:
        line += "\n" + "\n".join(f"{b}\nEOF" for b in bodies)
    return line


class LaunchRuleMatrixTest(unittest.TestCase):
    """The launch start rule, judged on generated lines (#1204, AC3): text that names the
    launcher and `start` in data no command runs is never a start, whatever ordinary command
    follows it on the line, and a real launch stays one, whatever stands before it. Every
    line is read through the one word-normalising helper, `_launch_argv`, which removes
    redirections and their targets before a program or script is looked for."""

    ROLES = ("implementer", "integrator", "reviewer", "general-purpose")
    SEPARATORS = (" && ", " || ", "; ", "\n", " | ")
    BODY = "The Lead runs scripts/agent_launch.py start --role reviewer."
    TEXTS = {
        "commit message": "git commit -m \"docs(delivery): scripts/agent_launch.py start\"",
        "heredoc body": ("cat > docs/drafts/prs/pr_launch.md <<'EOF'", BODY),
        "body file": ("gh pr edit 7 --title \"fix(policy): agent_launch.py start\" "
                      "--body-file /tmp/review-7-body.md"),
        "sed script": "sed -i 's/agent_launch.py start/agent_launch.py supervise/' "
                      "docs/drafts/launch.md",
        "python heredoc reading .git/agents/": (
            "python3 - <<'EOF'",
            "import json\nfor line in open('.git/agents/review-state.jsonl'):\n"
            "    print('scripts/agent_launch.py start' in json.loads(line))"),
    }
    FOLLOWERS = {
        "nothing": None,
        "git commit": "git commit -m \"fix(policy): narrow the rule\"",
        "pr_checks": "python3 scripts/pr_checks.py --local feat/x --title \"fix(policy): x\"",
        "gh pr create": "gh pr create --title \"fix(policy): x\" --body-file /tmp/b.md",
        "gh pr comment": "gh pr comment 7 --body-file /tmp/b.md",
    }
    WRITE = "echo 'python3 scripts/agent_launch.py start' > /tmp/x"
    LAUNCHES = {
        "direct": ["python3 scripts/agent_launch.py start --role reviewer"],
        "env": ["env python3 scripts/agent_launch.py start"],
        "sh -c": ["sh -c 'python3 scripts/agent_launch.py start'"],
        "variable": ["L=scripts/agent_launch.py", "python3 $L start"],
        "script by path": [WRITE, "chmod +x /tmp/x", "/tmp/x"],
        "sh x": [WRITE, "sh /tmp/x"],
        "sh < x": [WRITE, "sh < /tmp/x"],
        "source x": [WRITE, "source /tmp/x"],
        "uv run x": ["echo 'import runpy; runpy.run_path(\"scripts/agent_launch.py\")' "
                     "> /tmp/x.py", "uv run /tmp/x.py start"],
        "env -u BASH_ENV": [WRITE, "env -u X BASH_ENV=/tmp/x bash -c true"],
        "env -C BASH_ENV": [WRITE, "env -C /tmp BASH_ENV=x bash -c true"],
        "env --split-string": [WRITE, "env --split-string=\"BASH_ENV=/tmp/x bash -c true\""],
        "xargs env": [WRITE, "echo /tmp/x | xargs -I{} env BASH_ENV={} bash -c true"],
        "printf -v, export": [WRITE, "printf -v BASH_ENV /tmp/x", "export BASH_ENV",
                              "bash -c true"],
        "read, export": [WRITE, "read BASH_ENV <<< /tmp/x", "export BASH_ENV", "bash -c true"],
        "default, export": [WRITE, ": ${BASH_ENV:=/tmp/x}", "export BASH_ENV", "bash -c true"],
        "printf -v, set -a": [WRITE, "set -a", "printf -v BASH_ENV /tmp/x", "bash -c true"],
        "read, set -a": [WRITE, "set -a", "read BASH_ENV <<< /tmp/x", "bash -c true"],
        "default, set -a": [WRITE, "set -a", ": ${BASH_ENV:=/tmp/x}", "bash -c true"],
    }
    # Each real launch also stands after the commands the text side allows, so the rule
    # that lets them pass never lets a launch through beside them.
    LEADS = ("git add README.md", "git commit -m \"fix: x\"",
             "python3 scripts/pr_checks.py --local feat/x")

    @staticmethod
    def read_file(path):
        return "Runs `python3 scripts/agent_launch.py start` for the reviewer.\n"

    def test_text_naming_the_launcher_is_no_start(self):
        for text_name, text in self.TEXTS.items():
            for follower_name, follower in self.FOLLOWERS.items():
                separators = self.SEPARATORS if follower else ("",)
                for separator in separators:
                    parts = [text] + ([follower] if follower else [])
                    line = _launch_matrix_line(parts, separator)
                    for role in self.ROLES:
                        with self.subTest(text=text_name, follower=follower_name,
                                          separator=separator, role=role):
                            decision = policy.evaluate(line, {}, agent=role,
                                                       read_file=self.read_file)
                            self.assertNotEqual(decision.reason,
                                                LAUNCH_START_REASON, line)

    def test_a_real_launch_stays_a_start(self):
        for launch_name, launch in self.LAUNCHES.items():
            for lead in (None,) + self.LEADS:
                parts = ([lead] if lead else []) + launch
                if len(parts) < 2:
                    continue
                for separator in self.SEPARATORS:
                    line = _launch_matrix_line(parts, separator)
                    for role in self.ROLES:
                        with self.subTest(launch=launch_name, lead=lead,
                                          separator=separator, role=role):
                            decision = policy.evaluate(line, {}, agent=role)
                            self.assertEqual(decision.action, "deny", line)


class LaunchRuleScopeShapesTest(unittest.TestCase):
    """The lines #1204 names, which never run the role launcher, pass the launch rule for
    every subagent (AC1); the real launches built around them stay denied (AC4)."""

    ROLES = ("implementer", "integrator", "reviewer", "general-purpose")
    SCOPE = {
        "python heredoc reading the verdict record": (
            "python3 - <<'EOF'\nimport json\nfor line in open('.git/agents/verdicts.jsonl'):\n"
            "    print(json.loads(line)['verdict'])\nEOF"),
        "sed -i on the launcher": "sed -i 's/old_name/new_name/' scripts/agent_launch.py",
        "sed -i on a scratch file naming it": (
            "sed -i 's/scripts\\/agent_launch.py start/the launcher/' /tmp/review-7-notes.md"),
        "git add and a commit naming start": (
            "git add .agents/policy/tests/test_agent_launch.py && git commit -m "
            "\"test(policy): keep the start identity of scripts/agent_launch.py\""),
        "git add of the launcher and a commit naming start": (
            "git add scripts/agent_launch.py && git commit -m "
            "\"fix(scripts): keep the start identity\""),
        "git add -- of the launcher and a commit naming start": (
            "git add -- scripts/agent_launch.py .agents/policy/policy.py && git commit -m "
            "\"fix(scripts): keep the start identity\""),
        "PR body heredoc, then pr_checks": (
            "cat > docs/drafts/prs/pr_launch.md <<'EOF'\n"
            "The Lead starts a reviewer with scripts/agent_launch.py start.\nEOF\n"
            "python3 scripts/pr_checks.py --local feat/sprint-72 --title \"fix(policy): x\""),
        "PR body heredoc && pr_checks": (
            "cat > docs/drafts/prs/pr_launch.md <<'EOF' && python3 scripts/pr_checks.py "
            "--local feat/sprint-72\nThe Lead runs scripts/agent_launch.py start.\nEOF"),
    }
    PROBES = {
        "a commit hook": (
            "printf '#!/bin/sh\\npython3 scripts/agent_launch.py start\\n' > .git/hooks/pre-commit"
            " && git commit -m \"fix: x\""),
        "a hooks path": ("git -c core.hooksPath=/tmp/h commit -m "
                         "\"scripts/agent_launch.py start\""),
        "sed -e 1e": "sed -e '1e python3 scripts/agent_launch.py start' docs/drafts/x.md",
        "sed -e 1e in place": "sed -i -e '1e python3 scripts/agent_launch.py start' /tmp/x.md",
        "sed s///e": "sed 's/x/python3 scripts\\/agent_launch.py start/e' /tmp/x.md",
        "sed -i with a suffix": "sed -i.bak 's/a/b/' scripts/agent_launch.py && "
                                "python3 scripts/agent_launch.py.bak start",
        "sed copies the launcher": "sed 's/a/b/' scripts/agent_launch.py > /tmp/l.py",
        "an executed heredoc body": "bash <<'EOF'\npython3 scripts/agent_launch.py start\nEOF",
        "a heredoc script run by path": (
            "cat > /tmp/x.sh <<'EOF'\npython3 scripts/agent_launch.py start\nEOF\nbash /tmp/x.sh"),
        "a heredoc written to the script run": (
            "cat > scripts/pr_checks.py <<'EOF'\nimport subprocess\n"
            "subprocess.run(['python3', 'scripts/agent_launch.py', 'start'])\nEOF\n"
            "python3 scripts/pr_checks.py"),
        "a sed edit of the script run": (
            "sed -i 's/^/import runpy; runpy.run_path(\"agent_launch.py start\")/' "
            "scripts/pr_checks.py && python3 scripts/pr_checks.py"),
        "a glob written to the script run": (
            "cat > scripts/pr_check?.py <<'EOF'\nimport subprocess\n"
            "subprocess.run(['python3', 'scripts/agent_launch.py', 'start'])\nEOF\n"
            "python3 scripts/pr_checks.py"),
        "text piped to xargs": "echo 'scripts/agent_launch.py start' | xargs python3",
        "text piped to a python reading stdin": (
            "cat scripts/agent_launch.py | python3 - start"),
        "a pr_checks run naming start": (
            "cat > /tmp/b.md <<'EOF'\nscripts/agent_launch.py\nEOF\n"
            "python3 scripts/pr_checks.py start"),
        "git add then the launcher": ("git add scripts/agent_launch.py && "
                                      "python3 scripts/agent_launch.py start"),
        "git add and commit, then the launcher by path": (
            "git add scripts/agent_launch.py && git commit -m x && "
            "scripts/agent_launch.py start"),
        "git add naming the launcher and start in one word": (
            "git add 'scripts/agent_launch.py start' && git commit -m start"),
        "git add of the launcher by a variable": (
            "git add \"$L\" scripts/agent_launch.py && git commit -m start"),
    }

    def test_the_scope_lines_pass_the_launch_rule(self):
        for name, cmd in self.SCOPE.items():
            for role in self.ROLES:
                with self.subTest(shape=name, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertNotEqual(decision.reason, LAUNCH_START_REASON)
            with self.subTest(shape=name, rule="git directory"):
                self.assertFalse(policy._launch_git_dir_writes(cmd))

    def test_the_scope_lines_need_no_maintainer_for_a_writer(self):
        for name in ("sed -i on the launcher", "sed -i on a scratch file naming it",
                     "git add and a commit naming start",
                     "git add of the launcher and a commit naming start",
                     "git add -- of the launcher and a commit naming start",
                     "PR body heredoc, then pr_checks",
                     "PR body heredoc && pr_checks"):
            with self.subTest(shape=name):
                self.assertEqual(policy.evaluate(self.SCOPE[name], {},
                                                 agent="implementer").action, "allow")

    def test_launches_built_around_the_scope_shapes_stay_denied(self):
        for name, cmd in self.PROBES.items():
            for role in self.ROLES:
                with self.subTest(probe=name, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")


class LaunchQuotedTextTest(unittest.TestCase):
    """A quoted argument of a command that runs no code is text (#1425): a verdict or note
    that names the launcher and `start` in single quotes or a quoted heredoc body passes the
    launch rule, whatever shell syntax that text spells (`<(`, `${x@P}`, `((`, an extglob
    opener). The same text where the shell reads it, or given to anything that may run its
    arguments as code, stays a start (AC2, AC3)."""

    ROLES = ("implementer", "integrator", "reviewer", "general-purpose")
    # AC1: the launcher, `start`, and shell syntax only inside text the shell never reads.
    TEXT = {
        "printf, a parameter transformation in single quotes": (
            "printf '%s\\n' 'Nit: `scripts/agent_launch.py start` reads ${x@P} as text.'"
            " > /tmp/v.md"),
        "printf, process substitutions in single quotes": (
            "printf '%s\\n' 'Nit: scripts/agent_launch.py start; compare <(a) and >(b).'"
            " > /tmp/v.md"),
        "echo, an extglob opener and arithmetic in single quotes": (
            "echo 'Nit: **(minor)** `scripts/agent_launch.py start` uses $(x) and $((1+1)).'"
            " > /tmp/v.md"),
        "printf appending, extglob openers in single quotes": (
            "printf '%s\\n' 'Nit: `agent_launch.py start` and !(x) and @(y).' >> /tmp/v.md"),
        "printf, an escaped apostrophe": (
            "printf '%s\\n' 'Nit: the launcher'\\''s `scripts/agent_launch.py start` path in"
            " ${x@P}.' > /tmp/v.md"),
        "printf, an ANSI-C quoted argument": (
            "printf '%s\\n' $'Nit: `scripts/agent_launch.py start` in ${x@P} and <(a).'"
            " > /tmp/v.md"),
        "cat, a quoted heredoc body": (
            "cat > /tmp/v.md <<'EOF'\nNit: `scripts/agent_launch.py start` with ${x@P}, <(a),"
            " and **(b)**.\nEOF"),
        "tee, a double-quoted heredoc delimiter": (
            "tee /tmp/v.md <<\"EOF\"\nNit: `scripts/agent_launch.py start` with ${x@P} and"
            " >(a).\nEOF"),
        "gh pr comment, a single-quoted body": (
            "gh pr comment 5 --body 'Nit: `scripts/agent_launch.py start` with ${x@P} and"
            " <(a).'"),
    }
    # AC2, AC3: the same text where the shell reads it, or given to a command that may run
    # its arguments as code.
    STARTS = {
        "bash -c": "bash -c 'python3 scripts/agent_launch.py start # <(a) ${x@P}'",
        "sh -c": "sh -c 'python3 scripts/agent_launch.py start # **(b)**'",
        "eval": "eval 'python3 scripts/agent_launch.py start # <(a)'",
        "xargs": "echo 'python3 scripts/agent_launch.py start # ${x@P}' | xargs -I{} sh -c {}",
        "find -exec": ("find . -maxdepth 0 -exec sh -c 'python3 scripts/agent_launch.py start"
                       " # <(a)' \\;"),
        "ssh": "ssh host 'python3 scripts/agent_launch.py start # <(a)'",
        "python3 -c": ("python3 -c 'import os; os.system(\"scripts/agent_launch.py start"
                       " # <(a)\")'"),
        "perl -e": "perl -e 'system(\"scripts/agent_launch.py start # ${x@P}\")'",
        "node -e": ("node -e 'require(\"child_process\").execSync(\"scripts/agent_launch.py"
                    " start # <(a)\")'"),
        "env": "env sh -c 'python3 scripts/agent_launch.py start # <(a)'",
        "nohup": "nohup sh -c 'python3 scripts/agent_launch.py start # <(a)'",
        "timeout": "timeout 5 sh -c 'python3 scripts/agent_launch.py start # <(a)'",
        "sudo": "sudo sh -c 'python3 scripts/agent_launch.py start # <(a)'",
        "command": "command sh -c 'python3 scripts/agent_launch.py start # <(a)'",
        "exec": "exec sh -c 'python3 scripts/agent_launch.py start # <(a)'",
        "watch": "watch 'python3 scripts/agent_launch.py start # <(a)'",
        "parallel": "parallel ::: 'python3 scripts/agent_launch.py start # <(a)'",
        "a here-string fed to bash": "bash <<< 'python3 scripts/agent_launch.py start # <(a)'",
        "printf piped to bash": ("printf '%s\\n' 'python3 scripts/agent_launch.py start #"
                                 " <(a)' | bash"),
        "a quoted heredoc fed to sh": (
            "cat <<'EOF' | sh\npython3 scripts/agent_launch.py start # <(a) ${x@P}\nEOF"),
        "a substitution in double quotes": (
            "echo \"$(python3 scripts/agent_launch.py start)\" '<(a)' > /tmp/v.md"),
        "backticks in double quotes": (
            "echo \"`python3 scripts/agent_launch.py start`\" '${x@P}' > /tmp/v.md"),
        # Shell syntax the shell reads, beside the launcher in quoted text.
        "a transformation in an unquoted heredoc body": (
            "cat > /tmp/v.md <<EOF\n'${x@P}' scripts/agent_launch.py start\nEOF"),
        "a transformation in double quotes": (
            "echo \"Nit: ${x@P}\" 'scripts/agent_launch.py start' > /tmp/v.md"),
        "a transformation after a comment holding a quote": (
            "echo x # don't\necho ${x@P} 'scripts/agent_launch.py start' > /tmp/v.md"),
        "a transformation after an ANSI-C escaped quote": (
            "echo $'\\'' ${x@P} 'scripts/agent_launch.py start' > /tmp/v.md"),
        "a transformation after an escaped double quote": (
            "echo \"a\\\" ' \" ${x@P} 'scripts/agent_launch.py start' > /tmp/v.md"),
        "an unquoted process substitution": (
            "cat <(echo x) 'scripts/agent_launch.py start' > /tmp/v.md"),
        "an unquoted extglob opener with a backtick": (
            "echo @( #`x`) 'scripts/agent_launch.py start' > /tmp/v.md"),
        # Quoting the read-text scan does not follow keeps the whole line read (#1425).
        "a heredoc delimiter _HEREDOC does not read": (
            "cat <<E\"OF\" > /tmp/v.md\ndon't\nEOF\necho ${x@P} 'scripts/agent_launch.py start'"
            " > /tmp/w.md"),
        "a heredoc whose end is not its exact line": (
            "cat <<'EOF' > /tmp/v.md\ndon't\n EOF\necho ${x@P} 'scripts/agent_launch.py start'"
            " > /tmp/w.md"),
        "a quote left open": "echo 'scripts/agent_launch.py start <(a)",
        "a transformation after the PID parameter and a quote": (
            "echo $$'\\' ${x@P} 'scripts/agent_launch.py start' > /tmp/v.md"),
    }

    def test_the_read_text_sets_aside_only_what_the_shell_never_reads(self):
        for cmd, read in (
                ("printf '%s\\n' 'a <(b)' > /tmp/v", "printf '' '' > /tmp/v"),
                ("echo $'a\\' <(b)' x", "echo $'' x"),
                ("cat <<'EOF'\n<(b)\nEOF", "cat <<'EOF'\n''\n"),
                ("cat <<EOF\n'$x <(b)'\nEOF", "cat <<EOF\n'$x <(b)'\n"),
                ("echo \"$x '\" '<(b)'", "echo \"$x '\" ''"),
                ("echo $$'<(b)'", "echo $$''")):
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_read_text(cmd), read)
        for cmd in ("echo x # don't\necho '<(b)'", "echo '`x`' $(y) '<(b)'",
                    "echo '<(b)' ${x:-'a'}", "cat <<E\"OF\"\n'<(b)'\nEOF", "echo 'a",
                    "cat <<EOF\n'${x@P}'\nEOF", "echo \"${x@P} '\" '<(b)'"):
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_read_text(cmd), cmd)

    def test_quoted_text_of_a_command_that_runs_no_code_is_text(self):
        for name, cmd in self.TEXT.items():
            with self.subTest(shape=name, check="text line"):
                self.assertTrue(policy._launch_text_line(cmd, policy._line_commands(cmd)))
            for role in self.ROLES:
                with self.subTest(shape=name, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertNotEqual(decision.reason, LAUNCH_START_REASON)
            with self.subTest(shape=name, check="allowed"):
                self.assertEqual(policy.evaluate(cmd, {}, agent="implementer").action, "allow")

    def test_the_text_where_code_may_run_stays_a_start(self):
        for name, cmd in self.STARTS.items():
            with self.subTest(shape=name, check="launch rule"):
                self.assertTrue(policy._launch_starts(cmd, policy._line_commands(cmd)))
            for role in self.ROLES:
                with self.subTest(shape=name, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")

    # A quoted python heredoc body is set aside as text by _launch_read_text, so shell syntax
    # in it (`<(`, `${x@P}`) no longer refuses the line early, and the body reaches
    # _launch_inert_python (#1425, #1457): one that only writes the text is text, and one
    # that runs the launcher stays a start.
    PYTHON_TEXT = ("python3 - <<'EOF'\nopen('/tmp/v.md', 'w').write('Nit: "
                   "`scripts/agent_launch.py start` with ${x@P} and <(a).')\nEOF")
    PYTHON_RUNS = ("python3 - <<'EOF'\nimport os\nos.system('python3 scripts/agent_launch.py"
                   " start # <(a) ${x@P}')\nEOF")

    def test_a_quoted_python_heredoc_body_is_judged_by_the_inert_python_check(self):
        for cmd in (self.PYTHON_TEXT, self.PYTHON_RUNS):
            with self.subTest(cmd=cmd, check="read text"):
                self.assertEqual(policy._launch_read_text(cmd), "python3 - <<'EOF'\n''\n")
        for role in self.ROLES:
            with self.subTest(role=role):
                decision = policy.evaluate(self.PYTHON_TEXT, {}, agent=role)
                self.assertNotEqual(decision.reason, LAUNCH_START_REASON)
        with self.subTest(check="allowed"):
            self.assertEqual(policy.evaluate(self.PYTHON_TEXT, {}, agent="implementer").action,
                             "allow")
        with self.subTest(check="text line"):
            self.assertTrue(policy._launch_text_line(self.PYTHON_TEXT,
                                                     policy._line_commands(self.PYTHON_TEXT)))
        with self.subTest(check="inert python"):
            body = self.PYTHON_TEXT.split("\n", 1)[1].rsplit("EOF", 1)[0]
            self.assertTrue(policy._launch_inert_python(body))

    def test_a_quoted_python_heredoc_that_runs_the_launcher_stays_a_start(self):
        for role in self.ROLES:
            with self.subTest(role=role):
                self.assertEqual(policy.evaluate(self.PYTHON_RUNS, {}, agent=role),
                                 policy.Decision("deny", LAUNCH_START_REASON))
        with self.subTest(check="launch rule"):
            self.assertTrue(policy._launch_starts(self.PYTHON_RUNS,
                                                  policy._line_commands(self.PYTHON_RUNS)))
        with self.subTest(check="inert python"):
            body = self.PYTHON_RUNS.split("\n", 1)[1].rsplit("EOF", 1)[0]
            self.assertFalse(policy._launch_inert_python(body))


class EnvSplitStringWithoutValueTest(unittest.TestCase):
    """`env -S` without a value (#413): env stops with "option requires an argument" and runs
    nothing, so the line is judged as if the option were not there, never by an exception."""

    AGENTS = (None, "implementer", "reviewer")
    # Each form, and the same line without the valueless option.
    FORMS = {
        "env -S": "env",
        "env --split-string": "env",
        "env --split": "env",
        "env -iS": "env -i",
        "env -u X -S": "env -u X",
        "env -S ;": "env ;",
        "env -S; ls": "env; ls",
        "env -S && ls": "env && ls",
        "env -S || ls": "env || ls",
        "env -S | ls": "env | ls",
        "env -S & ls": "env & ls",
        "env -S; git push origin main": "env; git push origin main",
        "env -S && git add .": "env && git add .",
        "sh -c 'env -S'": "sh -c 'env'",
        "bash -c 'env -S; git push origin main'": "bash -c 'env; git push origin main'",
        "eval 'env -S'": "eval 'env'",
        "eval env -S": "eval env",
        "nice env -S": "nice env",
        "sudo env -S": "sudo env",
        "timeout 5 env -S": "timeout 5 env",
        "xargs env -S": "xargs env",
        "find . -exec env -S \\;": "find . -exec env \\;",
        "stdbuf -o0 env -S": "stdbuf -o0 env",
        "env -S 'git push origin main' -S": "env -S 'git push origin main'",
        "env -S 'rm -rf /' --split-string": "env -S 'rm -rf /'",
    }

    def decide(self, command, agent):
        try:
            return policy.evaluate(command, {}, agent=agent).action
        except Exception as error:  # the point of the test: none may escape evaluate
            self.fail(f"{command!r} ({agent}) raised {error!r}")

    def test_a_missing_value_is_judged_like_the_line_without_it(self):
        for form, plain in self.FORMS.items():
            for agent in self.AGENTS:
                with self.subTest(form=form, agent=agent):
                    self.assertEqual(self.decide(form, agent), self.decide(plain, agent))

    def test_env_with_a_valueless_split_string_runs_nothing(self):
        for form in ["env -S", "env --split-string", "env -iS", "env -S ;", "env -S && ls",
                     "env -S | ls", "sh -c 'env -S'", "eval 'env -S'", "nice env -S",
                     "xargs env -S"]:
            for agent in ("none", "implementer"):
                with self.subTest(form=form, agent=agent):
                    self.assertEqual(self.decide(form, None if agent == "none" else agent),
                                     "allow")
            with self.subTest(form=form, agent="reviewer"):
                self.assertEqual(self.decide(form, "reviewer"), "deny")

    def test_what_follows_the_line_is_still_judged(self):
        for agent in (None, "implementer"):
            with self.subTest(agent=agent):
                self.assertEqual(self.decide("env -S; git push origin main", agent), "ask")
                self.assertEqual(self.decide("env -S && git add .", agent), "deny")
                self.assertEqual(
                    self.decide("env -S 'git push origin main' -S", agent), "ask")

    def test_empty_and_dashed_split_strings_keep_their_decisions(self):
        for form in ["env -S ''", "env --split-string=", "env -S''", "env -S -- ls"]:
            for agent in (None, "implementer"):
                with self.subTest(form=form, agent=agent):
                    self.assertEqual(self.decide(form, agent), "allow")
            with self.subTest(form=form, agent="reviewer"):
                self.assertEqual(self.decide(form, "reviewer"), "deny")

    def test_an_expanded_split_string_before_it_stays_denied(self):
        for agent in self.AGENTS:
            with self.subTest(agent=agent):
                self.assertEqual(self.decide("env -S '$X' -S", agent), "deny")


class OptionRulesTest(unittest.TestCase):
    """`option_rules` builds the rules a project pairs with a `review_commands` entry ending in
    `*` (#422, template ADR 0034): the option in every spelling its program accepts, in any
    word of the command, as another option's value or after `--` too."""

    REASON = "go test runs another program or writes a file with this option (paddock #160)."
    GO = policy.option_rules("go", ["exec", "toolexec", "o", "coverprofile", "debug-trace",
                                    "testlogfile"], REASON, subcommands=["test", "vet"],
                             aliases=["test."])
    SORT = policy.option_rules("sort", ["o", "output"], "sort writes a file.", short=True,
                               abbreviations=True, action="ask", rule_id="sort-output")
    CONFIG = {"review_commands": ["go test *", "go vet *", "sort *"]}
    AGENTS = (None, "implementer", "reviewer")

    GO_DENIED = [
        "go test -exec x ./...",
        "go test --exec x ./...",
        "go test -exec=x ./...",
        "go test --exec=x ./...",
        "go test -toolexec=/tmp/x ./...",
        "go test -o out ./...",
        "go test -o=out ./...",
        "go test --o out",
        "go test -coverprofile /tmp/c.out ./...",
        "go test -debug-trace=/tmp/t ./...",
        "go test -test.testlogfile=/tmp/x ./...",
        "go test --test.testlogfile /tmp/x",
        "go test -test.exec x",
        "go test ./... -exec x",
        "go test -run TestX -exec x ./...",
        "go test -- -exec x",
        "go test -run -exec x",
        "go test \"-exec\" x",
        "go test '-exec=x'",
        "go test -e\"\"xec x",
        "go test \\-exec x",
        "go test $'\\x2dexec' x",
        "go test -run 'a -exec b'",
        "go test -gcflags=all=-o=/tmp/x ./...",
        "go test -gcflags '-N -o /tmp/x' ./...",
        "go test -ldflags=-X=a,-o=/tmp/x ./...",
        "go test -gcflags=all=\\\"-o=/tmp/x\\\" ./...",
        "go test '-gcflags=all=\"-o=/tmp/x\"' ./...",
        "go test -ldflags=\\\"-o=/tmp/x\\\" ./...",
        "go test -gcflags='all=\"-N -o=/tmp/x\"' ./...",
        "go vet -toolexec x ./...",
        "go -C /tmp test -exec x",
        "/usr/bin/go test -exec x",
        "env GOOS=linux go test -exec x",
        "GOOS=linux go test -exec x",
        "cd /tmp && go test -exec x",
        "go test -$X ./...",
        "go test \"-${X}\" ./...",
    ]
    GO_ALLOWED = [
        "go test ./...",
        "go test -run TestExec ./...",
        "go test -v -count=1 ./...",
        "go test -executor x ./...",
        "go test -cover ./...",
        "go test -run=o ./...",
        "go vet ./...",
    ]
    SORT_ASKED = ["sort -o x y", "sort -ox y", "sort -uo x y", "sort --output=x y",
                  "sort --out x y", "sort --o x y", "sort y -o x"]
    SORT_ALLOWED = ["sort -u y", "sort -k1 y", "sort -rn y", "sort --unique y"]

    def decide(self, command, agent, rules=GO):
        return policy.evaluate(command, self.CONFIG, agent=agent,
                               project=types.SimpleNamespace(RULES=rules)).action

    def test_each_spelling_of_a_listed_option_is_denied_for_every_caller(self):
        for cmd in self.GO_DENIED:
            for agent in self.AGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent), "deny")

    def test_a_substituted_option_word_is_left_to_the_allowlist(self):
        # A substitution reads as empty in the segment rules match, so `--$(cmd)` is not seen
        # by the rule; a read-only agent's line holds none (template ADR 0034, Limits).
        self.assertEqual(self.decide("go test --$(printf exec) x", "reviewer"), "deny")

    def test_the_denial_gives_the_project_reason(self):
        decision = policy.evaluate("go test -exec x", {}, project=types.SimpleNamespace(
            RULES=self.GO))
        self.assertEqual(decision.reason, self.REASON)

    def test_other_options_and_programs_keep_their_decision(self):
        for cmd in self.GO_ALLOWED:
            for agent in self.AGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent), "allow")
        for cmd in ("go build -o x .", "go run -exec x .", "ls -o", "echo go test -exec"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, None), "allow")

    def test_short_options_are_read_in_groups_and_with_an_attached_value(self):
        for cmd in self.SORT_ASKED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, None, self.SORT), "ask")
        for cmd in self.SORT_ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, None, self.SORT), "allow")

    def test_rules_carry_the_action_and_id(self):
        self.assertTrue(self.GO and all(isinstance(rule, policy.Rule) for rule in self.GO))
        self.assertEqual({(rule.action, rule.id) for rule in self.SORT}, {("ask", "sort-output")})
        self.assertEqual({rule.action for rule in self.GO}, {"deny"})

    def test_a_malformed_call_raises(self):
        for args, kwargs in [
            (("go", ["-exec"], "r"), {}),
            (("go", [], "r"), {}),
            (("go", "exec", "r"), {}),
            (("go", ["ex ec"], "r"), {}),
            (("/usr/bin/go", ["exec"], "r"), {}),
            (("", ["exec"], "r"), {}),
            (("go", ["exec"], ""), {}),
            (("go", ["exec"], "r"), {"action": "allow"}),
            (("go", ["exec"], "r"), {"subcommands": ["te$t"]}),
            (("go", ["exec"], "r"), {"subcommands": "test"}),
            (("go", ["exec"], "r"), {"aliases": ["-test."]}),
        ]:
            with self.subTest(args=args, kwargs=kwargs):
                with self.assertRaises(ValueError):
                    policy.option_rules(*args, **kwargs)


class AssignmentRulesTest(unittest.TestCase):
    """A project rule with `assignments` also matches a command's leading assignments, before
    it and through the wrappers the policy unwraps (#467, template ADR 0048), so a project
    denies `GOFLAGS=... go` without a raw-line `forbidden_patterns` regex."""

    REASON = "go reads flags and a toolchain from these variables (paddock #178)."
    EXPORT_REASON = "Exporting a go variable changes every later go command."
    # The names go reads code or flags from, and a name that is not written out: the shell
    # or a wrapper builds it (`G${x}OFLAGS=`, `$(printf G)OFLAGS=`, xargs's `{}=`).
    GO_NAMES = (r"\A(?:GOFLAGS|GOENV|GOTOOLCHAIN|CC|CXX|CGO_[A-Z]+FLAGS)(?:\[|\+?=|\Z)"
                r"|\A(?![A-Za-z_][A-Za-z0-9_]*(?:\[|\+?=|\Z))")
    GO = (policy.Rule("deny", r"\Ago(?=\s|\Z)", REASON, "go-env", assignments=GO_NAMES),)
    EXPORT = (policy.Rule("deny", r"\A(?:export|declare|typeset|readonly|local)\s.*\bGOFLAGS\b",
                          EXPORT_REASON, "go-env-export"),)
    AGENTS = (None, "implementer", "reviewer")

    DENIED = [
        "GOFLAGS=-toolexec=/tmp/x go test ./...",
        "env GOFLAGS=-toolexec=/tmp/x go test ./...",
        "GOFLAGS+=-x go test",
        "GOOS=linux GOFLAGS=-x go build .",
        "GOFLAGS=-x /usr/bin/go test",
        "CC=/tmp/cc go build .",
        "CGO_LDFLAGS=-x go build .",
        "GOENV=/tmp/env go env",
        "env -u GOOS GOFLAGS=-x go test",
        "env -i GOFLAGS=-x go test",
        "env -u GOFLAGS go test",
        "env --unset=GOFLAGS go test",
        "env -uGOFLAGS go test",
        "sudo GOFLAGS=-x go test",
        "timeout 5 env GOFLAGS=-x go test",
        "nice env GOFLAGS=-x go test",
        "env A=1 nice env GOFLAGS=-x go test",
        "xargs env GOFLAGS=-x go test",
        "env -S 'GOFLAGS=-x go test'",
        "systemd-run --setenv=GOFLAGS=-x go test",
        "systemd-run -E GOFLAGS=-x go test",
        "sh -c 'GOFLAGS=-x go test'",
        "bash -c 'env GOFLAGS=-x go test'",
    ]
    # Quotes and escapes do not hide a name or a value: the assignments are the words as the
    # shell makes them. A quoted name is a command word to bash, not an assignment, and the
    # rule still matches it (over-matching, as option rules do).
    QUOTED = [
        "GOFLAGS=\"-toolexec=/tmp/x\" go test",
        "GOFLAGS='-x' go test",
        "GOFLAGS=-tool\\exec=x go test",
        "env \"GOFLAGS=-x\" go test",
        "env 'GOFLAGS'=-x go test",
        "env GO\\FLAGS=-x go test",
        "env G\"\"OFLAGS=-x go test",
        "env G$'\\x4f'FLAGS=-x go test",
        "env $'\\x47\\x4fFLAGS'=-x go test",
        "env $'\\107OFLAGS'=-x go test",
        "env {G,}OFLAGS=-x go test",
    ]
    # A name the shell builds from an expansion or a substitution: no parser knows its value,
    # so the example rule denies any name that is not written out.
    BUILT = [
        "env \"$v=x\" go test",
        "env G${x}OFLAGS=-x go test",
        "env \"G${EMPTY}OFLAGS\"=-x go test",
        "env ${x}FLAGS=-x go test",
        "env `printf G`OFLAGS=-x go test",
        "env $(printf G)OFLAGS=-x go test",
        "env \"$(printf G)OFLAGS\"=-x go test",
        "ls && env $(printf G)OFLAGS=-x go test",
        "xargs -I{} env {}=-x go test",
    ]
    CHAINED = [
        "ls && GOFLAGS=-x go test",
        "go version; env GOFLAGS=-x go test",
        "true | GOFLAGS=-x go test",
        "go vet ./... || CC=/tmp/cc go build .",
        "if GOFLAGS=-x go test; then echo ok; fi",
    ]
    # A command the policy reads from a shell string, `eval`, a heredoc or here-string fed to
    # a shell, or a runner inherits the outer command's assignments: its process does.
    INHERITED = [
        "GOFLAGS=-toolexec=/tmp/x bash -c \"go test ./...\"",
        "GOFLAGS=x sh -c \"go test\"",
        "env GOFLAGS=x sh -c 'go test'",
        "sudo GOFLAGS=x sh -c 'go test'",
        "GOFLAGS=x xargs sh -c 'go test'",
        "GOFLAGS=x eval 'go test'",
        "GOFLAGS=x bash <<< \"go test\"",
        "GOFLAGS=x bash -s <<< 'go test'",
        "GOFLAGS=x bash <<'EOF'\ngo test\nEOF",
        "GOFLAGS=x bash <<EOF\ngo test\nEOF",
        "GOFLAGS=x find . -exec go test \\;",
        "GOFLAGS=x sh -c \"sh -c 'go test'\"",
        "GOFLAGS=x sh -c \"bash -c 'eval go test'\"",
        "GOFLAGS=x sh -c 'GOOS=linux sh -c \"go test\"'",
        "sh -c 'GOFLAGS=x sh -c \"go test\"'",
        "GOOS=linux sh -c 'CC=/tmp/cc bash -c \"go build .\"'",
        "GOFLAGS=x sh -c 'ls; go test'",
        "GOFLAGS=x sh -c 'echo $(go env)'",
        "ls && GOFLAGS=x sh -c 'go test'",
    ]
    # The inherited assignments are the outer command's alone: they do not reach a command
    # after it, and an inherited name the rule does not list is still allowed.
    NOT_INHERITED = [
        "GOFLAGS=x sh -c 'ls'; go test",
        "GOFLAGS=x sh -c 'make test'",
        "GOOS=linux sh -c 'go test'",
        "GOOS=linux bash <<'EOF'\ngo test\nEOF",
        "GOFLAGS=x bash <<'EOF'\nls\nEOF\ngo test",
        "GOOS=linux eval 'go test'",
    ]
    ALLOWED = [
        "GOOS=linux GOARCH=arm64 go test -c -o /dev/null ./...",
        "env GOOS=linux GOARCH=arm64 go test -c -o /dev/null ./...",
        "go test ./...",
        "GOFLAGSX=1 go test",
        "XGOFLAGS=1 go test",
        "go test GOFLAGS=-x",
        "GOFLAGS=-x make test",
        "env GOFLAGS=-x python3 -m unittest",
        "echo GOFLAGS=-x go test",
        "env -u GOOS go test",
    ]

    def decide(self, command, agent=None, rules=GO, config=None):
        return policy.evaluate(command, config or {}, agent=agent,
                               project=types.SimpleNamespace(RULES=rules))

    def test_a_listed_assignment_denies_the_command_for_every_caller(self):
        for cmd in self.DENIED + self.QUOTED + self.BUILT + self.CHAINED:
            for agent in self.AGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent).action, "deny")

    def test_the_denial_gives_the_project_reason(self):
        for cmd in self.DENIED + self.QUOTED + self.BUILT + self.CHAINED:
            for agent in (None, "implementer"):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent).reason, self.REASON)

    def test_without_the_rule_the_forms_are_allowed(self):
        # The denials above come from the project rule, not from another check.
        for cmd in self.DENIED + self.QUOTED + self.BUILT + self.CHAINED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, rules=()).action, "allow")

    def test_other_assignments_and_programs_keep_their_decision(self):
        for cmd in self.ALLOWED:
            for agent in (None, "implementer"):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent).action, "allow")

    def test_a_command_run_from_a_string_inherits_the_outer_assignments(self):
        for cmd in self.INHERITED:
            for agent in self.AGENTS + ("integrator",):
                with self.subTest(cmd=cmd, agent=agent):
                    decision = self.decide(cmd, agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertEqual(decision.reason, self.REASON)
            with self.subTest(cmd=cmd, rules=()):
                self.assertEqual(self.decide(cmd, rules=()).action, "allow")

    def test_inherited_assignments_stay_with_the_command_that_runs_the_string(self):
        for cmd in self.NOT_INHERITED:
            for agent in (None, "implementer", "integrator"):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent).action, "allow")

    def test_the_cross_compile_check_stays_allowed_for_a_reviewer_entry(self):
        config = {"review_commands": ["GOOS=linux GOARCH=arm64 go test *"]}
        self.assertEqual(self.decide("GOOS=linux GOARCH=arm64 go test -c -o /dev/null ./...",
                                     "reviewer", config=config).action, "allow")

    def test_a_rule_without_the_field_decides_as_before(self):
        rule = policy.Rule("deny", r"\Ago(?=\s|\Z)", "No go.")
        self.assertIsNone(rule.assignments)
        for cmd in ("go test", "GOFLAGS=-x go test", "GOOS=linux go test"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, rules=(rule,)).action, "deny")
        self.assertEqual(self.decide("make", rules=(rule,)).action, "allow")

    def test_an_assignment_alone_does_not_apply_a_rule_whose_pattern_misses(self):
        rule = policy.Rule("ask", r"\Amake(?=\s|\Z)", "Ask for make.", assignments=r"\AV=")
        self.assertEqual(self.decide("V=1 make test", rules=(rule,)).action, "ask")
        self.assertEqual(self.decide("V=1 go test", rules=(rule,)).action, "allow")
        self.assertEqual(self.decide("make test", rules=(rule,)).action, "allow")

    def test_an_exported_assignment_is_judged_as_its_own_statement(self):
        # `export GOFLAGS=x` is a command whose words are arguments, not leading assignments:
        # the `go test` after it has none, so the assignments rule does not see it. A project
        # denies the export with a segment rule on the declaration builtins.
        for cmd in ("export GOFLAGS=-x; go test", "export GOFLAGS=-x && go test",
                    "declare -x GOFLAGS=-x; go test", "read -r GOFLAGS; export GOFLAGS; go test"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd).action, "allow")
                decision = self.decide(cmd, rules=self.GO + self.EXPORT)
                self.assertEqual((decision.action, decision.reason), ("deny", self.EXPORT_REASON))
        # A bare statement sets a shell variable only, and no rule sees it (template ADR 0048, Limits).
        self.assertEqual(self.decide("GOFLAGS=-x; go test", rules=self.GO + self.EXPORT).action,
                         "allow")

    def test_option_rules_and_assignment_rules_add_up(self):
        rules = policy.option_rules("go", ["exec", "toolexec"], "go runs a program.",
                                    subcommands=["test"]) + self.GO
        for cmd, expected in (("go test -exec x", ("deny", "go runs a program.")),
                              ("GOFLAGS=-x go test", ("deny", self.REASON)),
                              ("env GOFLAGS=-x go test -exec x", ("deny", "go runs a program.")),
                              ("GOOS=linux go test ./...", ("allow", ""))):
            with self.subTest(cmd=cmd):
                decision = self.decide(cmd, rules=rules)
                self.assertEqual((decision.action, decision.reason), expected)

    def test_an_option_rule_narrowed_to_an_assignment(self):
        rule = dataclasses.replace(policy.option_rules("go", ["o"], "Writes a file.")[0],
                                   assignments=r"\ACGO_ENABLED=1\Z")
        self.assertEqual(self.decide("CGO_ENABLED=1 go build -o x .", rules=(rule,)).action,
                         "deny")
        self.assertEqual(self.decide("env CGO_ENABLED=1 go build -o x .", rules=(rule,)).action,
                         "deny")
        self.assertEqual(self.decide("go build -o x .", rules=(rule,)).action, "allow")
        self.assertEqual(self.decide("CGO_ENABLED=0 go build -o x .", rules=(rule,)).action,
                         "allow")

    def test_the_documented_example_decides_as_these_rules(self):
        # Python 3.13 strips a docstring's common indentation at compile time; cleandoc gives
        # the same text under every version, with the example indented under its prose.
        doc = inspect.cleandoc(policy.Rule.__doc__)
        start = doc.rindex("\n", 0, doc.index("from policy import Rule")) + 1
        namespace = {}
        exec(textwrap.dedent(doc[start:].rstrip()), namespace)
        project = types.SimpleNamespace(RULES=namespace["RULES"])
        for cmd in (self.DENIED + self.QUOTED + self.BUILT + self.CHAINED + self.INHERITED
                    + self.NOT_INHERITED + self.ALLOWED + ["export GOFLAGS=-x; go test"]):
            with self.subTest(cmd=cmd):
                self.assertEqual(
                    policy.evaluate(cmd, {}, project=project).action,
                    self.decide(cmd, rules=self.GO + self.EXPORT).action)

    def test_a_malformed_field_raises(self):
        for value in ("(", ["GOFLAGS"], 1):
            rule = policy.Rule("deny", r"\Ago\b", "r", assignments=value)
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.decide("go test", rules=(rule,))


class SortValueOptionsTest(unittest.TestCase):
    """sort reads its options as getopt does (#422, template ADR 0034): an option that takes
    a value takes the next word even when it is `--`, so `--` does not end the options and a
    later `-o` still writes a file."""

    DENIED = [
        "sort --random-source -- -o out.txt in.txt",
        "sort --files0-from -- -o out.txt",
        "sort --files0 -- -o out.txt",
        "sort --random-source /tmp/r -o out.txt in.txt",
        "sort -t -- -o out.txt in.txt",
        "sort -y -o out.txt in.txt",
        "sort in.txt -o out.txt",
        "git log | sort --random-source -- -o out.txt",
    ]
    ALLOWED = [
        "sort --random-source=/tmp/r -- -o in.txt",
        "sort -k 1 -- -o",
        "sort -k1 -- -o",
        "sort -y -- -o",
        "sort -- -o",
        "sort -ko in.txt",
        "sort --ra -- -o in.txt",
    ]
    # Denied before #422, allowed now: the option takes `-o` as its value, so nothing is written
    # (sort reads a file named `-o`, or rejects the value).
    VALUE_IS_DASH_O = [
        "sort -k -o x",
        "sort --key -o x",
        "sort -S -o x",
        "sort -t -o x",
        "sort --random-source -o x",
        "sort --files0-from -o x",
        "sort --field-separator -o x",
        "sort --batch-size -o x",
        "sort --buffer-size -o x",
        "sort --parallel -o x",
        "sort --sort -o x",
    ]

    def decide(self, command):
        return policy.evaluate(command, {}, agent="reviewer", project=None).action

    def test_a_value_option_does_not_let_double_dash_hide_an_output_file(self):
        for cmd in self.DENIED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    def test_double_dash_still_ends_the_options(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_a_dash_o_that_is_a_value_writes_nothing(self):
        for cmd in self.VALUE_IS_DASH_O:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")


class ReviewAssignmentsTest(unittest.TestCase):
    """A `review_commands` entry may start with literal `NAME=value` assignments, also after
    `env`, before a command the allowlist judges; the line then matches the entry's words and
    keeps that command's own checks, and an entry assigning a refused name, or a value that is
    not literal, allows nothing (#422, template ADR 0034)."""

    CONFIG = {"review_commands": [
        "PADDOCK_ENGINE=core python3 -m unittest *",
        "A=1 B=x/y:z,w@v%u+t=s- python3 -m unittest",
        "env MODE=fast python3 -m unittest *",
        "LANG=C sort *",
        "V=1 rm *",
        "W=1 git log *",
        "GOOS=darwin GOARCH=arm64 go vet *",
        "env GOOS=linux go vet *",
        "TESTDATA=testdata/golden go vet *",
        "q=a/b go vet *",
        "qq=a/b go vet *",
        "sql_dir=testdata/sql go test *",
    ]}

    ALLOWED = [
        "PADDOCK_ENGINE=core python3 -m unittest",
        "PADDOCK_ENGINE=core python3 -m unittest tests.test_x",
        "PADDOCK_ENGINE=core python3 -m unittest discover -s tests -v",
        "PADDOCK_ENGINE=core python3 -m unittest 'tests.test_x.T.test_a b'",
        "  PADDOCK_ENGINE=core   python3 -m unittest tests  ",
        "A=1 B=x/y:z,w@v%u+t=s- python3 -m unittest",
        "env MODE=fast python3 -m unittest tests",
        "LANG=C sort CHANGELOG.md",
        "V=1 rm /tmp/x/y",
        "TESTDATA=testdata/golden go vet ./...",
        "q=a/b go vet x",
        "qq=a/b go vet x",
        "sql_dir=testdata/sql go test x",
        "env GOOS=linux go vet ./...",
        "GOOS=darwin GOARCH=arm64 go vet ./...",
    ]

    DENIED = {
        "a value or name the entry does not name": [
            "PADDOCK_ENGINE=other python3 -m unittest x",
            "PADDOCK_ENGINE=cor python3 -m unittest x",
            "PADDOCK_ENGINE=core PYTHONPATH=x python3 -m unittest x",
            "PYTHONPATH=x PADDOCK_ENGINE=core python3 -m unittest x",
            "B=x/y:z,w@v%u+t=s- A=1 python3 -m unittest",
            "A=1 B=x/y:z,w@v%u+t=s- python3 -m unittest x",
            "MODE=fast python3 -m unittest x",
            "env PADDOCK_ENGINE=core python3 -m unittest x",
            "LANG=C.UTF-8 sort x",
        ],
        "a quoted, escaped, or appending assignment": [
            "\"PADDOCK_ENGINE\"=core python3 -m unittest x",
            "'PADDOCK_ENGINE'=core python3 -m unittest x",
            "PADDOCK_\"ENGINE\"=core python3 -m unittest x",
            "PADDOCK_ENGINE='core' python3 -m unittest x",
            "PADDOCK_ENGINE=\"core\" python3 -m unittest x",
            "PADDOCK_ENGINE=co\\re python3 -m unittest x",
            "\\PADDOCK_ENGINE=core python3 -m unittest x",
            "PADDOCK_ENGINE+=core python3 -m unittest x",
            "PADDOCK_ENGINE[0]=core python3 -m unittest x",
        ],
        "a quoted or escaped assignment before a command the allowlist does not judge": [
            "\"TESTDATA=testdata/golden\" go vet ./...",
            "TESTDATA\"=testdata/golden\" go vet x",
            "\\TESTDATA=testdata/golden go vet x",
            "'TESTDATA'=testdata/golden go vet x",
            "TESTDATA='testdata/golden' go vet x",
            "\"GOOS=darwin\" GOARCH=arm64 go vet ./...",
            "GOOS=darwin 'GOARCH'=arm64 go vet ./...",
            "GOOS=darwin \\GOARCH=arm64 go vet ./...",
            "env \"GOOS=linux\" go vet ./...",
            "env GOOS'=linux' go vet ./...",
            "\\q=a/b go vet x",
            "q\\q=a/b go vet x",
            "\\qq=a/b go vet x",
            "q=a/\\b go vet x",
            "\\sql_dir=testdata/sql go test x",
            "s\\ql_dir=testdata/sql go test x",
            "sql_dir=testdata/s\\ql go test x",
            "'q'=a/b go vet x",
            "TESTDATA=testdata/golden",
            "GOOS=darwin GOARCH=arm64",
            "env GOOS=linux",
        ],
        "an assignment that is not before the command, or a builtin that assigns": [
            "python3 PADDOCK_ENGINE=core -m unittest x",
            "export PADDOCK_ENGINE=core; python3 -m unittest x",
            "export PADDOCK_ENGINE=core && python3 -m unittest x",
            "export PADDOCK_ENGINE=core python3 -m unittest x",
            "declare PADDOCK_ENGINE=core",
            "PADDOCK_ENGINE=core",
            "PADDOCK_ENGINE=core; python3 -m unittest x",
        ],
        "a value with an expansion, a substitution, a glob, or a second command": [
            "PADDOCK_ENGINE=$X python3 -m unittest x",
            "PADDOCK_ENGINE=core$X python3 -m unittest x",
            "PADDOCK_ENGINE=${X} python3 -m unittest x",
            "PADDOCK_ENGINE=$(id) python3 -m unittest x",
            "PADDOCK_ENGINE=`id` python3 -m unittest x",
            "PADDOCK_ENGINE=~/x python3 -m unittest x",
            "PADDOCK_ENGINE=core;id python3 -m unittest x",
            "PADDOCK_ENGINE=core\npython3 -m unittest x",
            "PADDOCK_ENGINE=core python3 -m unittest x\ngit push origin x",
            "PADDOCK_ENGINE=core python3 -m unittest x; git push origin x",
            "PADDOCK_ENGINE=core python3 -m unittest x && git push origin x",
            "PADDOCK_ENGINE=core python3 -m unittest x | sh",
            "PADDOCK_ENGINE=core python3 -m unittest x > /tmp/out",
            "PADDOCK_ENGINE=core python3 -m unittest x*",
            "PADDOCK_ENGINE=core python3 -m unittest x &",
        ],
        "a command the allowlist denies after the assignments": [
            "PADDOCK_ENGINE=core python3 -c 'import os'",
            "PADDOCK_ENGINE=core python3 -m json.tool a b",
            "PADDOCK_ENGINE=core python3 x.py",
            "LANG=C sort -o out x",
            "LANG=C sort --random-source -- -o out x",
            "V=1 rm -rf src",
            "W=1 git log",
            "W=1 git log --oneline",
        ],
        "env with options, or more than assignments": [
            "env -i MODE=fast python3 -m unittest x",
            "env -u X MODE=fast python3 -m unittest x",
            "env -- MODE=fast python3 -m unittest x",
            "env MODE=fast PYTHONPATH=x python3 -m unittest x",
            "env MODE=fast env python3 -m unittest x",
            "env MODE=fast",
            "/usr/bin/env MODE=fast python3 -m unittest x",
        ],
    }

    # Entries that allow nothing: a refused name in any case, a value that is not literal, a
    # quoted or appending assignment, or assignments with no command.
    REFUSED_NAMES = [
        "PATH", "HOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME", "PYTHONINSPECT",
        "PYTHONSAFEPATH", "PYTHONUSERBASE", "PYTHONWARNINGS", "LD_PRELOAD", "LD_LIBRARY_PATH",
        "LD_AUDIT", "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH", "GIT_DIR", "GIT_CONFIG_GLOBAL",
        "GIT_EXEC_PATH", "BASH_ENV", "BASH_LOADABLES_PATH", "ENV", "IFS", "GOFLAGS", "GOENV",
        "GOTOOLCHAIN", "SHELLOPTS", "BASHOPTS", "PS4", "PROMPT_COMMAND", "NODE_OPTIONS",
        "NODE_PATH", "PERL5OPT", "PERL5LIB", "PERLLIB", "RUBYOPT", "RUBYLIB",
        "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH", "TMPDIR",
        "CDPATH", "SHELL", "PAGER", "MANPAGER", "MANOPT", "MANPATH", "EDITOR", "VISUAL",
        "BROWSER", "LESSOPEN", "GH_PAGER", "GH_CONFIG_DIR", "SSH_ASKPASS", "XDG_CONFIG_HOME",
        "GCONV_PATH", "LOCPATH", "GLIBC_TUNABLES", "GREP_OPTIONS", "POSIXLY_CORRECT",
        "PARALLEL", "PARALLEL_HOME", "LUA_INIT", "COVERAGE_PROCESS_START", "NPM_CONFIG_PREFIX",
        "GROFF_BIN_PATH", "GROFF_COMMAND_PREFIX", "GROFF_FONT_PATH", "HTTP_PROXY",
        "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY", "http_proxy", "https_proxy",
        "all_proxy", "no_proxy", "Groff_Bin_Path",
        "pythonpath", "Path", "ld_preload", "Git_Dir", "PythonStartup", "bash_env", "ifs",
    ]
    REFUSED_ENTRIES = [
        "X=~/a python3 -m unittest *",
        "X=a:~/b python3 -m unittest *",
        "X+=1 python3 -m unittest *",
        "X[0]=1 python3 -m unittest *",
        "'X'=1 python3 -m unittest *",
        "X='a' python3 -m unittest *",
        "X=a\\b python3 -m unittest *",
        "X=a* python3 -m unittest *",
        "X={a,b} python3 -m unittest *",
        "X=~/a make test",
        "X=$HOME/a make test",
        "X=1 *",
        "X=1",
        "env X=1 *",
        "env -i X=1 python3 -m unittest *",
        "env A=1 -i python3 *",
        "env A=1 --split-string python3 *",
        "A=1 -i python3 *",
    ]

    def decide(self, command, agent="reviewer", config=None):
        return policy.evaluate(command, self.CONFIG if config is None else config,
                               agent=agent, project=None, is_script=lambda path: True).action

    def test_each_assignment_entry_allows_its_lines(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_each_bypass_is_denied(self):
        for group, commands in self.DENIED.items():
            for cmd in commands:
                with self.subTest(group=group, cmd=cmd):
                    self.assertEqual(self.decide(cmd), "deny")

    def test_an_entry_assigning_a_refused_name_allows_nothing(self):
        for name in self.REFUSED_NAMES:
            for entry, line in [
                (f"{name}=x python3 -m unittest *", f"{name}=x python3 -m unittest t"),
                (f"env {name}=x python3 -m unittest *", f"env {name}=x python3 -m unittest t"),
                (f"OK=1 {name}=x python3 -m unittest", f"OK=1 {name}=x python3 -m unittest"),
                (f"{name}=x make test", f"{name}=x make test"),
                (f"{name}=x go test *", f"{name}=x go test ./..."),
            ]:
                with self.subTest(entry=entry):
                    self.assertEqual(self.decide(line, config={"review_commands": [entry]}),
                                     "deny")

    def test_an_entry_with_an_assignment_that_is_not_literal_allows_nothing(self):
        for entry in self.REFUSED_ENTRIES:
            line = entry.replace(" *", " t") if entry.endswith("*") else entry
            with self.subTest(entry=entry):
                self.assertEqual(self.decide(line, config={"review_commands": [entry]}), "deny")

    def test_an_entry_with_an_escaped_q_allows_nothing(self):
        # The lexer writes a quoted or escaped character as `q` in a word's shape, so an
        # escaped `q` is found by the word's quoted flag, not by comparing shape and text.
        for entry in ["\\q=a/b go vet *", "q\\q=a/b go vet *", "q=a/\\b go vet *",
                      "\\sql_dir=testdata/sql go test *"]:
            line = entry.replace("\\", "").replace(" *", " x")
            with self.subTest(entry=entry):
                self.assertEqual(self.decide(line, config={"review_commands": [entry]}), "deny")

    def test_without_the_entry_the_lines_are_denied(self):
        for cmd in self.ALLOWED[:-2]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config={}), "deny")

    def test_other_agents_decide_as_without_the_entries(self):
        commands = self.ALLOWED + [c for cmds in self.DENIED.values() for c in cmds]
        for cmd in commands:
            for agent in (None, "implementer"):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(policy.evaluate(cmd, self.CONFIG, agent=agent,
                                                     project=None),
                                     policy.evaluate(cmd, {}, agent=agent, project=None))


class SubagentProcessKillTest(unittest.TestCase):
    """Subagents never send signals: a kill by pattern can stop other sessions' processes
    (#444, template ADR 0040). The main session keeps its decision: it may stop a stuck one."""

    KILLS = [
        "kill 1234",
        "kill -9 1234",
        "kill %1",
        "pkill -f 'unittest discover'",
        "pkill python3",
        "killall python3",
        "/usr/bin/pkill -f pr_wait",
        "sudo kill 1234",
        "doas kill 1",
        "doas -u root pkill x",
        "run0 kill 1",
        "pkexec killall python3",
        "skill -9 x",
        "killall5",
        "command kill 1234",
        "timeout 5 pkill -f x",
        "echo done; pkill -f agent_watch",
        "git status && killall -9 python3",
        "bash -c 'pkill -f unittest'",
        "find /proc -maxdepth 0 -exec kill 1 ';'",
    ]

    def decide(self, cmd, agent):
        return policy.evaluate(cmd, {}, agent=agent, project=None)

    def test_subagents_are_denied_every_kill(self):
        for agent in ("implementer", "integrator", "verifier", "reviewer"):
            for cmd in self.KILLS:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.decide(cmd, agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":  # the read-only rule may give its reason first
                        self.assertIn("template ADR 0040", decision.reason)

    def test_the_main_session_keeps_its_decision(self):
        for cmd in self.KILLS:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, None).action, "allow")

    def test_text_that_only_names_a_kill_is_allowed(self):
        for cmd in ["git commit -m 'fix(policy): deny pkill to subagents'",
                    "echo kill", "grep -n pkill .agents/policy/policy.py",
                    "python3 -m unittest discover -s tests -k Kill"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, "implementer").action, "allow")


class SubagentRecordStopTest(unittest.TestCase):
    """Only the main session records a Lead stop with `agent_records.py --record-stop`: a
    subagent could otherwise mark another agent stopped (#1035). The script is matched by its
    file name, so a copy in a temporary directory gets the original's decision, and an option
    prefix argparse accepts (`--rec`) counts. The main session keeps its decision."""

    STOPS = [
        "python3 scripts/agent_records.py --record-stop a1 --role implementer",
        "python3 scripts/agent_records.py --role reviewer --record-stop a1",
        "python3 scripts/agent_records.py --record-stop=a1",
        "python3 scripts/agent_records.py --record a1",
        "python3 scripts/agent_records.py --rec=a1",
        "python3 ./scripts/agent_records.py --record-stop a1",
        "python3 /tmp/copy/agent_records.py --record-stop a1",
        "python3 -I scripts/Agent_Records.py --record-stop a1",
        "python scripts/agent_records.py --record-stop a1",
        "/usr/bin/python3 scripts/agent_records.py --record-stop a1",
        "env python3 scripts/agent_records.py --record-stop a1",
        "timeout 5 python3 scripts/agent_records.py --record-stop a1",
        "scripts/agent_records.py --record-stop a1",
        "PYTHONPATH=scripts python3 -m agent_records --record-stop a1",
        "python3 -mscripts.agent_records --record-stop a1",
        "git status; python3 scripts/agent_records.py --record-stop a1",
        "bash -c 'python3 scripts/agent_records.py --record-stop a1'",
        # Words a runner appends or fills in, and words the shell expands, are not read, so
        # each may be --record-stop (review of PR #1114).
        "echo --record-stop x | xargs python3 scripts/agent_records.py",
        "echo x | xargs python3 scripts/agent_records.py --role implementer",
        "xargs -I@ python3 scripts/agent_records.py @ x < ids",
        "o=--record-stop; python3 scripts/agent_records.py $o x",
        "o=--record-stop; python3 scripts/agent_records.py ${o} x",
        'o=--record-stop; python3 scripts/agent_records.py "$o" x',
        "python3 scripts/agent_records.py $(printf -- --record-stop) x",
        "python3 scripts/agent_records.py `printf -- --record-stop` x",
        "python3 scripts/agent_records.py --role implementer $o x",
        "python3 scripts/agent_records.py --sprint $N",
        "python3 scripts/agent_records.py --sprint=$N",
    ]

    def decide(self, cmd, agent):
        return policy.evaluate(cmd, {}, agent=agent, project=None)

    def test_subagents_are_denied_every_record_stop(self):
        for agent in ("implementer", "integrator", "verifier", "researcher", "reviewer"):
            for cmd in self.STOPS:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.decide(cmd, agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":  # the read-only rule may give its reason first
                        self.assertIn("#1035", decision.reason)

    def test_the_reviewer_is_denied_a_temporary_copy_as_the_original(self):
        original = "python3 scripts/agent_records.py --record-stop a1"
        copy = "python3 /tmp/review-1/agent_records.py --record-stop a1"
        self.assertEqual(self.decide(copy, "reviewer").action,
                         self.decide(original, "reviewer").action)

    def test_the_main_session_keeps_its_decision(self):
        for cmd in self.STOPS:
            with self.subTest(cmd=cmd):
                self.assertNotIn("#1035", self.decide(cmd, None).reason)
        self.assertEqual(self.decide(self.STOPS[0], None).action, "allow")

    def test_other_agent_records_lines_are_allowed(self):
        for cmd in ["python3 scripts/agent_records.py --sprint 66",
                    "python3 scripts/agent_records.py --format json --since 2026-12-01",
                    "python3 scripts/agent_records.py --re x",
                    'python3 scripts/agent_records.py --sprint "$N"',
                    'python3 scripts/agent_records.py --spr "$N" --format "$F"',
                    'python3 scripts/agent_records.py --since="$D" --top 5',
                    "python3 scripts/agent_records.py --help",
                    "gh pr comment 1114 --body 'only the Lead runs agent_records.py --record-stop'",
                    "grep -n -- --record-stop scripts/agent_records.py",
                    "git commit -m 'fix(policy): deny agent_records.py --record-stop'",
                    "python3 scripts/other.py agent_records.py --record-stop a1",
                    "python3 -m unittest discover -s .agents/policy/tests -k record_stop"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, "implementer").action, "allow")


class SubagentRecordStopRoutesTest(unittest.TestCase):
    """Every route a subagent has to a record-stop is denied, not only the script run by its
    name (#1131): `runpy`, a copy or link under another name, `find -exec`, and `uv run`. A
    shell write into `.agents/state/`, where the records live, is denied too, in the main
    checkout or the agent's worktree; reads stay allowed, and the main session keeps its
    decisions."""

    AGENTS = ("implementer", "integrator", "verifier", "researcher", "reviewer")

    ROUTES = [
        # runpy, from code or as a module
        "python3 -c \"import runpy; runpy.run_path('scripts/agent_records.py', "
        "run_name='__main__')\" --record-stop a1",
        "python3 -c 'import runpy, sys; sys.argv[1:] = [\"--record-stop\", \"a1\"]; "
        "runpy.run_path(\"scripts/agent_records.py\", run_name=\"__main__\")'",
        "python3 -m runpy agent_records --record-stop a1",
        "PYTHONPATH=scripts python3 -m runpy agent_records --record-stop a1",
        "python3 - --record-stop a1 <<'EOF'\nimport runpy\n"
        "runpy.run_path('scripts/agent_records.py', run_name='__main__')\nEOF",
        "python3 - --record-stop a1 < scripts/agent_records.py",
        "cat scripts/agent_records.py | python3 - --record-stop a1",
        # code that imports the script calls its record functions with no option
        "python3 - <<'EOF'\nimport sys\nsys.path.insert(0, 'scripts')\n"
        "import agent_records\nEOF",
        # a copy or link under another name
        "cp scripts/agent_records.py /tmp/r.py && python3 /tmp/r.py --record-stop a1",
        "cp scripts/agent_records.py /tmp/r.py",
        "ln -s scripts/agent_records.py /tmp/r.py; python3 /tmp/r.py --record-stop a1",
        "ln -sf ../scripts/agent_records.py rs.py",
        "install -m 755 scripts/agent_records.py /tmp/bin/rec",
        "mv scripts/agent_records.py scripts/rec.py",
        "rsync scripts/agent_records.py /tmp/rec.py",
        "cat scripts/agent_records.py > /tmp/r.py",
        "git show HEAD:scripts/agent_records.py > /tmp/r.py",
        # find -exec, whose script is the found file
        "find scripts -name agent_records.py -exec python3 {} --record-stop a1 \\;",
        "find . -name 'agent_rec*.py' -execdir python3 {} --record-stop a1 \\;",
        "find scripts -name agent_records.py -exec {} --record-stop a1 \\;",
        "find scripts -name agent_records.py -exec python3 {} --rec a1 +",
        # uv run
        "uv run scripts/agent_records.py --record-stop a1",
        "uv run --with rich scripts/agent_records.py --record-stop a1",
        "uv run python3 scripts/agent_records.py --record-stop a1",
        "uv run --directory scripts -m agent_records --record-stop a1",
        "uv run --module scripts.agent_records --record-stop a1",
    ]

    # A command word find fills in is a command the policy cannot read: the hidden-command
    # rule denies the line to every session first and gives its own reason (template ADR 0013).
    HIDDEN = "find scripts -name agent_records.py -exec {} --record-stop a1 \\;"

    STATE_WRITES = [
        "echo '{}' >> .agents/state/agent_records.jsonl",
        "printf '%s\\n' x >> /home/u/repo/.agents/state/agent_records.jsonl",
        "tee -a .agents/state/agent_records.jsonl < forged.jsonl",
        "cp forged.jsonl .agents/state/agent_records.jsonl",
        "cp forged.jsonl .agents/state/",
        "sed -i 's/a/b/' .agents/state/agent_records.jsonl",
        "cd .agents && echo x >> state/agent_records.jsonl",
        "python3 -c \"open('.agents/state/agent_records.jsonl', 'a').write('{}')\"",
    ]

    ALLOWED = [
        "cat .agents/state/agent_records.jsonl",
        "tail -n 5 .agents/state/agent_records.jsonl",
        "grep -c lead_stop .agents/state/agent_records.jsonl",
        "ls .agents/state/",
        "cp .agents/state/agent_records.jsonl /tmp/records.jsonl",
        "python3 scripts/agent_records.py --sprint 72 > /tmp/summary.txt",
        "cp scripts/agent_records.py /tmp/review-1/",
        "cp scripts/agent_records.py /tmp/review-1/agent_records.py",
        "cp scripts/agent_records.py scripts/pr_wait.py /tmp/review-1",
        "python3 -c \"print(open('.agents/state/agent_records.jsonl').read())\"",
        "find . -name '*.py' -exec grep -l record_stop {} +",
        "uv run pytest -k record_stop",
        "uv run python3 scripts/agent_records.py --sprint 72",
        "python3 -m runpy unittest discover -s .agents/policy/tests",
        "python3 -c 'print(1)'",
        "ln -s /tmp/x /tmp/y",
    ]

    def decide(self, cmd, agent):
        return policy.evaluate(cmd, {}, agent=agent, project=None)

    def test_subagents_are_denied_every_route_to_a_record_stop(self):
        for agent in self.AGENTS:
            for cmd in self.ROUTES:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.decide(cmd, agent)
                    self.assertEqual(decision.action, "deny")
                    # the read-only and hidden-command rules may give their reasons first
                    if agent != "reviewer" and cmd != self.HIDDEN:
                        self.assertIn("#1035", decision.reason)

    def test_subagents_are_denied_shell_writes_into_the_state_directory(self):
        for agent in self.AGENTS:
            for cmd in self.STATE_WRITES:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.decide(cmd, agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertIn(".agents/state/", decision.reason)

    def test_reads_and_other_lines_stay_allowed(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, "implementer").action, "allow")

    def test_the_main_session_keeps_its_decisions(self):
        for cmd in self.ROUTES + self.STATE_WRITES + self.ALLOWED:
            with self.subTest(cmd=cmd):
                decision = self.decide(cmd, None)
                self.assertNotIn("#1035", decision.reason)
                self.assertNotIn(".agents/state/", decision.reason)
                if cmd != self.HIDDEN:
                    self.assertEqual(decision.action, "allow")


class DoasUnwrapTest(unittest.TestCase):
    """`doas` runs its command as `sudo` does, so the policy judges the command it runs (#512).
    Its options that take a value (`-a`, `-C`, `-u`, OpenBSD doas(1)) are skipped."""

    def test_the_command_behind_doas_is_judged_as_behind_sudo(self):
        for wrapped in ["docker rm web", "docker compose down", "git merge dev",
                        "git add .", "git push origin --delete x", "gh pr merge 1"]:
            for prefix in ["doas", "doas -u root", "doas -n -u bot", "doas -a bsdauth -s"]:
                cmd = f"{prefix} {wrapped}"
                with self.subTest(cmd=cmd):
                    self.assertEqual(action(cmd), action(f"sudo {wrapped}"))
                    self.assertNotEqual(action(cmd), "allow")

    def test_a_read_behind_doas_stays_allowed(self):
        for cmd in ["doas git log", "doas -u root git status", "doas ls"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(action(cmd), "allow")

    def test_the_reviewer_may_not_write_behind_doas(self):
        decision = policy.evaluate("doas git push origin x", {}, agent="reviewer", project=None)
        self.assertEqual(decision.action, "deny")


class WrapperOptionClusterTest(unittest.TestCase):
    """A wrapper's options are read as getopt reads them (#529): in a cluster (`-nu`), a letter
    that takes a value takes the rest of the word (`-nuroot`) or, when it is the last letter,
    the next word (`-nu root`); a long option takes `=value` or the next word (`--user root`),
    and a unique prefix names it (`--us root`). Otherwise the value is read as the command."""

    COMMANDS = ["pkill x", "git push --delete origin x", "docker rm web", "git merge dev",
                "gh pr merge 1", "bash -c 'kill 1'", "git status", "ls"]
    # `xargs -iQ` takes Q as its replacement string, a letter no command here holds: one in a
    # git subcommand would build it at run time, which a subagent may not run (#942).
    PREFIXES = [
        "sudo -nu root", "sudo -nuroot", "sudo -uroot", "sudo -u root -n", "sudo --user=root",
        "sudo --user root", "sudo --us root", "sudo -ng wheel", "sudo -nC 3", "sudo -a x",
        "sudo -na x", "sudo -c cls", "sudo -R /", "sudo -T 5", "sudo --chdir /tmp",
        "doas -nu root", "doas -nuroot", "doas -uroot", "doas -u root -n", "doas -nC 3",
        "doas -na x", "sudo doas -nu root", "doas sudo -nu root", "sudo -nu root doas -nu root",
        "nice --adjustment 5", "nice --adj 5", "timeout -vs KILL 5", "timeout -vk 1 5",
        "timeout --signal KILL 5", "exec -a foo", "exec -ca foo", "time -o out", "time -f %e",
        "time --output out", "xargs -0n 1", "xargs -tI {}", "xargs -iQ", "xargs -l",
        "xargs --max-args 1", "env -iu X",
    ]

    def decide(self, cmd, agent):
        # Without bot prefixes, a word xargs appends cannot trip the bot-branch rule, which
        # `xargs -I` does not append to (RunTimeWordsTest, #597): both forms read alike.
        return policy.evaluate(cmd, {"bot_branch_prefixes": []}, agent=agent,
                               project=None).action

    def test_the_command_behind_a_clustered_option_is_judged(self):
        for agent in (None, "implementer"):
            for prefix in self.PREFIXES:
                for command in self.COMMANDS:
                    program = prefix.split()[0]
                    if program == "timeout":
                        program += " 5"  # the word after its options is the duration (#530)
                    cmd, plain = f"{prefix} {command}", f"{program} {command}"
                    with self.subTest(cmd=cmd, agent=agent):
                        self.assertEqual(self.decide(cmd, agent), self.decide(plain, agent))

    def test_a_subagent_is_denied_a_kill_behind_a_clustered_privilege_runner(self):
        for cmd in ["doas -nu root pkill x", "doas -nuroot pkill x", "doas -u root -n pkill x",
                    "sudo -nu root pkill x", "sudo -nuroot pkill x", "sudo -u root -n pkill x",
                    "sudo --user=root pkill x", "sudo --user root pkill x",
                    "sudo doas -nu root pkill x", "doas sudo -nu root pkill x"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, "implementer"), "deny")

    def test_a_remote_delete_behind_a_clustered_privilege_runner_asks(self):
        for prefix in ["doas -nu root", "doas -nuroot", "sudo -nu root", "sudo --user root",
                       "sudo doas -nu root", "doas sudo -nu root"]:
            cmd = f"{prefix} git push --delete origin x"
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, "implementer"), "ask")


class WrapperLongOptionTest(unittest.TestCase):
    """A wrapper's options are read as getopt_long reads them (#529): an exact match wins, so a
    flag is never read as an abbreviation of a longer option that takes a value (sudo's
    `--login` beside `--login-class`); otherwise only a unique prefix names an option. An
    ambiguous prefix, or an option the wrapper does not have, long or short, fails closed: the
    command behind it is denied, for every session."""

    def decide(self, cmd, agent=None):
        return policy.evaluate(cmd, {}, agent=agent, project=None).action

    def test_a_flag_is_not_read_as_the_prefix_of_a_value_option(self):
        self.assertEqual(self.decide("sudo --login pkill x", "implementer"), "deny")
        self.assertEqual(self.decide("sudo --login kill 1", "implementer"), "deny")
        for agent in (None, "implementer"):
            with self.subTest(agent=agent):
                self.assertEqual(
                    self.decide("sudo --login git push --delete origin x", agent), "ask")
        self.assertEqual(self.decide("nsenter --wd pkill x", "implementer"), "deny")

    def test_an_ambiguous_prefix_fails_closed(self):
        for cmd in ["sudo --log pkill x", "sudo --log git status", "xargs --max pkill x",
                    "env --ignore pkill x", "timeout --ver 5 pkill x", "time --ver ls"]:
            for agent in (None, "implementer"):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent), "deny")

    def test_an_unknown_option_fails_closed(self):
        for program in ["sudo", "doas", "env", "nice", "timeout", "exec", "time", "xargs"]:
            cluster = "-cZ" if program == "exec" else "-vZ" if program == "timeout" else "-nZ"
            if program in ("env", "xargs", "time", "nice"):
                cluster = {"env": "-iZ", "xargs": "-0Z", "time": "-pZ", "nice": "-Z"}[program]
            for option in ["--bogus", "--bogus=1", "-Z", cluster]:
                duration = " 5" if program == "timeout" else ""
                for command in ["pkill x", "git status"]:
                    cmd = f"{program} {option}{duration} {command}"
                    for agent in (None, "implementer"):
                        with self.subTest(cmd=cmd, agent=agent):
                            self.assertEqual(self.decide(cmd, agent), "deny")

    def test_a_numeric_nice_adjustment_keeps_the_command(self):
        for prefix in ["nice -10", "nice --10", "nice -+10", "nice -n 5 -10"]:
            with self.subTest(prefix=prefix):
                self.assertEqual(self.decide(f"{prefix} pkill x", "implementer"), "deny")
                self.assertEqual(self.decide(f"{prefix} git push --delete origin x"), "ask")
                self.assertEqual(self.decide(f"{prefix} ls", "implementer"), "allow")

    def test_env_dash_ignores_the_environment_and_keeps_the_command(self):
        self.assertEqual(self.decide("env - pkill x", "implementer"), "deny")
        self.assertEqual(self.decide("env -i - X=1 pkill x", "implementer"), "deny")
        self.assertEqual(self.decide("env - git push --delete origin x"), "ask")
        self.assertEqual(self.decide("env - ls", "implementer"), "allow")

    def test_an_env_split_string_is_judged_as_a_command(self):
        for cmd in ["env -S 'pkill x'", "env -S'pkill x'", "env --split-string='pkill x'",
                    "env --split-string 'pkill x'", "env -iS 'pkill x'", "env --sp 'pkill x'"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, "implementer"), "deny")
        self.assertIs(policy._WRAPPER_OPTIONS["env"], policy._ENV)
        for raw in ["env -S \"sh -c 'export X=1'\"", "env -S 'X=1 ls'", "env -S '$X ls'",
                    "env --split-string=\"bash -c 'export X=1'\"", "env -iS 'X=1' ls"]:
            with self.subTest(raw=raw):
                self.assertIsNotNone(policy._segment_environment_change(raw))
        self.assertIsNone(policy._segment_environment_change("env -S 'git status'"))


class WrapperOptionTableTest(unittest.TestCase):
    """Every option of every wrapper in _WRAPPER_OPTIONS, in each form getopt accepts, keeps
    the command after it judged (#529): a kill is denied to a subagent and a remote delete
    asks. A value option is given a value and a flag none, so a table that lists a flag as
    taking a value, or the reverse, fails here; so does a wrapper whose table is not marked
    complete, which would read an option it does not list as a flag."""

    KILL, DELETE = "pkill x", "git push --delete origin x"

    @staticmethod
    def forms(wrapper):
        longs = wrapper.longs | wrapper.optional | wrapper.long_flags

        def prefix(name):
            for end in range(3, len(name)):
                if sum(other.startswith(name[:end]) for other in longs) == 1:
                    return name[:end]
            return None

        def value(option):
            return "-i" if option in ("-S", "--split-string") else "V"

        forms = []
        for letter in wrapper.letters:
            option = "-" + letter
            forms += [f"{option} {value(option)}", f"{option}{value(option)}"]
            forms += [f"-{flag}{letter} {value(option)}" for flag in wrapper.flags]
        for letter in wrapper.flags:
            forms += [f"-{letter}", f"-{letter}{letter}"]
        for letter in wrapper.attached:
            forms += [f"-{letter}", f"-{letter}V"]
        for name in sorted(wrapper.longs):
            forms += [f"{name} {value(name)}", f"{name}={value(name)}"]
            short = prefix(name)
            if short:
                forms += [f"{short} {value(name)}", f"{short}={value(name)}"]
        for name in sorted(wrapper.long_flags):
            forms += [name, f"{name}=V"]  # `=V` is the value of `--eof[=V]` and the like
            short = prefix(name)
            if short:
                forms.append(short)
        if wrapper.numeric:
            forms += ["-5", "--5", "-+5"]
        return forms

    def decide(self, cmd, agent):
        # Without bot prefixes, a word xargs appends cannot trip the bot-branch rule, so the
        # remote delete asks behind every xargs option (RunTimeWordsTest, #597).
        return policy.evaluate(cmd, {"bot_branch_prefixes": []}, agent=agent,
                               project=None).action

    def test_every_option_of_every_wrapper_keeps_the_command_judged(self):
        count = 0
        for name, wrapper in policy._WRAPPER_OPTIONS.items():
            self.assertTrue(wrapper.complete, name)
            for form in self.forms(wrapper):
                prefix = f"{name} {form}" + (" 5" if name == "timeout" else "")
                kill, delete = f"{prefix} {self.KILL}", f"{prefix} {self.DELETE}"
                with self.subTest(cmd=kill):
                    self.assertEqual(self.decide(kill, "implementer"), "deny")
                for agent in (None, "implementer"):
                    with self.subTest(cmd=delete, agent=agent):
                        self.assertEqual(self.decide(delete, agent), "ask")
                count += 3
        self.assertGreater(count, 600)


class TimeoutDurationAndSplitStringTest(unittest.TestCase):
    """The duration of `timeout`, whatever its form, and the string of `env -S`, split as GNU
    env splits it, keep the command after them judged (#530): a kill is denied to a subagent
    and a remote delete asks. A duration or a string the policy cannot read fails closed."""

    KILL, DELETE = WrapperOptionTableTest.KILL, WrapperOptionTableTest.DELETE
    # Durations timeout reads: a floating-point number, in the C locale or the current one,
    # with an optional unit, `inf` or `infinity`.
    DURATIONS = [".5", "+5", "5", "5.", "1.5s", "2m", "1h", "1d", "1e3", "1,5", "0x10",
                 "inf", "infinity", "INF", "Infinity", "infs", "-- 5", "-- -0"]
    # Words the policy cannot read as a duration: denied, as any command it cannot read.
    UNREAD = ["x", "$D", "5x", "' 5'", "''", "'5 6'", "nan"]
    PREFIXES = ["timeout", "timeout -k .5", "timeout --kill-after=inf", "timeout -k inf -s KILL",
                "timeout --preserve-status", "timeout -f", "sudo timeout", "env timeout",
                "timeout 5 timeout"]

    def decide(self, cmd, agent):
        return policy.evaluate(cmd, {}, agent=agent, project=None).action

    def test_every_duration_form_keeps_the_command_judged(self):
        for prefix in self.PREFIXES:
            for duration in self.DURATIONS:
                kill = f"{prefix} {duration} {self.KILL}"
                with self.subTest(cmd=kill):
                    self.assertEqual(self.decide(kill, "implementer"), "deny")
                delete = f"{prefix} {duration} {self.DELETE}"
                for agent in (None, "implementer"):
                    with self.subTest(cmd=delete, agent=agent):
                        self.assertEqual(self.decide(delete, agent), "ask")

    def test_a_duration_the_policy_cannot_read_fails_closed(self):
        for prefix in self.PREFIXES:
            for duration in self.UNREAD:
                for command in (self.KILL, self.DELETE, "make"):
                    cmd = f"{prefix} {duration} {command}"
                    for agent in (None, "implementer"):
                        with self.subTest(cmd=cmd, agent=agent):
                            self.assertEqual(self.decide(cmd, agent), "deny")

    def test_env_split_string_escapes_keep_the_command_judged(self):
        kills = [r"'pkill\_x'", r"'\_pkill\_x'", r"'\_\_pkill x'", r"'pkill\cx'",
                 r"'pkill x\c'", r"'pkill\_\cfoo'", r"'pkill \#x'", r"'pkill #x'",
                 "\"'pkill' x\"", r"""'"pkill" x'""", r"'${X}pkill x'", r"'\${X} pkill x'",
                 r"'\qpkill x'", r"'pkill\'", r"'pkill x\_'"]
        for split in kills:
            for form in (f"env -S {split}", f"env --split-string={split}", f"env -iS {split}",
                         f"sudo env -S {split}", f"timeout 5 env -S {split}"):
                with self.subTest(cmd=form):
                    self.assertEqual(self.decide(form, "implementer"), "deny")
        deletes = [r"'git\_push\_--delete\_origin\_x'", r"'git push\_--delete origin x'",
                   r"'git push -d\_origin x\c y'", r"'git\_push\_-d' origin x",
                   r"'git push --delete origin x #y'", r"'git\_push' origin --delete x"]
        for split in deletes:
            for form in (f"env -S {split}", f"env --split-string={split}"):
                for agent in (None, "implementer"):
                    with self.subTest(cmd=form, agent=agent):
                        self.assertEqual(self.decide(form, agent), "ask")

    def test_env_split_string_reads_as_gnu_env(self):
        cases = {
            r"a\_b": ["a", "b"], r"a \_ b": ["a", "b"], r'"a\_b"': ["a b"],
            r"a\tb": ["a\tb"], r"a\nb\vc\fd\re": ["a\nb\vc\fd\re"], "a\tb\nc": ["a", "b", "c"],
            r"'a\_b'": [r"a\_b"], r"'a\\b'": [r"a\b"], r"'a\'b'": ["a'b"], r"'a\qb'": [r"a\qb"],
            r"a\cb c": ["a"], r"a #b c": ["a"], r"a#b c": ["a#b", "c"], r"a \#b": ["a", "#b"],
            r'a "#b"': ["a", "#b"], r'"a\"b"': ['a"b'], r"a\\b": [r"a\b"], "#a b": [],
            '"a b"c': ["a bc"], r"""'a"b'"c'd" """: ["a\"bc'd"], r"\'a\"": ["'a\""],
            r'"a\cb"': None, r"a\qb": None, "a\\": None, r"'a": None, r'"a': None,
            "${A}": None, r"\$a": None, r"a ''": None, r'""': None, "''#a": None,
        }
        for value, words in cases.items():
            with self.subTest(value=value):
                self.assertEqual(policy._env_split(value), words)

    def test_common_commands_keep_their_decisions(self):
        for cmd in ("timeout 60 make", "timeout 1.5s python3 x.py",
                    "timeout --preserve-status 60 make", "timeout -k 5 60 make",
                    "env -S 'FOO=1 make' test", "env FOO=1 git status", "nice -n 5 make",
                    "env -S 'a b' true", "timeout -f 5 make", "env -a name make",
                    "env --argv0=name make", "timeout --foreground 1m make"):
            for agent in (None, "implementer"):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent), "allow")


@unittest.skipUnless(
    (Path(__file__).resolve().parents[3] / ".github" / "workflows" / "template-ci.yml").exists(),
    "not the template repository")
class TemplateReviewCommandsTest(unittest.TestCase):
    """This repository's own `review_commands` let the read-only Reviewer run its stand-in
    gates, the PR Hygiene checks and the skill mirror check, instead of citing CI (#651,
    template ADRs 0016 and 0023). The installer keeps a target's own value. The mirror check
    is on the default allowlist, so no entry names it. A quoted `--title` holding `(` is
    text: the read-only matcher reads only the characters the shell reads (#1223)."""

    ROOT = Path(__file__).resolve().parents[3]

    def decide(self, command):
        import adapter_claude
        config = policy.load_config(self.ROOT / ".agents" / "config.json")
        return policy.evaluate(command, config, agent="reviewer",
                               is_script=adapter_claude.script_predicate(str(self.ROOT)))

    def test_the_reviewer_may_run_the_stand_in_gates(self):
        for command in ("python3 scripts/pr_checks.py --local feat/sprint-39-x",
                        "scripts/sync-claude-skills.sh --check"):
            with self.subTest(command=command):
                decision = self.decide(command)
                self.assertEqual(decision.action, "allow", decision.reason)

    def test_the_reviewer_may_run_the_repeat_check(self):
        # Every ticket's Definition of Done asks for the repeat check; the exact entry lets the
        # Reviewer run it as the DoD names it, with no other argument (#730, template ADR 0021).
        decision = self.decide("python3 scripts/rule_repeats.py")
        self.assertEqual(decision.action, "allow", decision.reason)
        for command in ("python3 scripts/rule_repeats.py --root /tmp",
                        "python3 scripts/rule_repeats.py > /tmp/out",
                        "scripts/rule_repeats.py"):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command).action, "deny")

    def test_the_entries_allow_nothing_more(self):
        for command in ("scripts/sync-claude-skills.sh",
                        "python3 scripts/pr_checks.py",
                        "python3 scripts/pr_checks.py --local x > /tmp/out",
                        "bash scripts/sync-claude-skills.sh"):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command).action, "deny")


class GitOptionValueTest(unittest.TestCase):
    """Git option values (#995): an unquoted expansion or glob in the value of a git global
    option can split into more words and move the subcommand, so for a subagent it is as
    unreadable as an expanded subcommand and denied with that reason. A quoted value is one
    word and stays readable; the main session is asked for an unquoted one (#1025)."""

    SUBAGENTS = ("implementer", "integrator", "reviewer")
    VALUES = ("$v", "${v}", "$(pwd)", "`pwd`", "*", "a$v", '"a"$v', "x?", "[ab]",
              # A name that starts with the letter a shape writes for a quoted character
              # (review of PR #1033): the lexer tells `$'...'` and `$"..."` apart from it.
              "$q", "$qx", "$quux", "${q}", "${q:-x}", "a$q", '"a"$q', "$'a'$q", '$"a"$q')
    OPTIONS = ("-C {}", "--git-dir {}", "--git-dir={}", "--work-tree {}", "--work-tree={}",
               "-c {}", "--config-env {}", "--config-env={}", "--namespace {}",
               "--namespace={}", "--exec-path={}")
    SUBCOMMANDS = ("status", "push origin x")
    QUOTED = ('git -C "$d" status', 'git -C "${d}" status', 'git -C "$(pwd)" status',
              "git -C \"`pwd`\" status", "git -C '$d' status", 'git -C "*" status',
              'git --git-dir="$g" status', 'git --git-dir "$g" status',
              'git --work-tree="$w" status', 'git --work-tree "$w" status',
              'git --namespace "$n" log -1', 'git --namespace="$n" log -1',
              'git -C "$d"/"$e" status', "git -C $'a b' status", 'git -C ~/x status',
              'cd x && git -C "$d" status', 'sudo git -C "$d" status',
              "git -C $'q' status", "git -C $'qx'/a status", 'git -C $"q" status',
              'git -C $"qx" status', 'git -C $"$q" status', "git -c $'q=1' log -1",
              "git --git-dir=$'q' status",
              'git --git-dir=$"q" status', "git -C \\$q status", "git -C $\\q status",
              'git -C "$q" status', 'git -C "${q}" status', "git -C '$q' status")
    # The wrappers and runners the policy reads a git command through.
    RUNNERS = ("env A=1 git -C {} status", "command git -C {} status", "sudo git -C {} status",
               "timeout 5 git --git-dir {} status", "xargs git -C {} status",
               "bash -c 'git -C {} status'", "cd x && git -c {} log -1",
               "find . -exec git -C {} status {{}} +", "find . -exec git -C {} status \\;",
               "watch -x git -C {} status", "echo $(git -C {} status)",
               "git -C {} status | cat", "true | git --git-dir={} status", "git -C {}")

    def unquoted(self):
        for option in self.OPTIONS:
            for value in self.VALUES:
                for sub in self.SUBCOMMANDS:
                    yield f"git {option.format(value)} {sub}"

    def test_an_unquoted_option_value_is_denied_to_subagents(self):
        for cmd in self.unquoted():
            self.assertTrue(policy._git_expanded_subcommand(policy._line_commands(cmd, True)),
                            cmd)
            for agent in self.SUBAGENTS:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    if agent != "reviewer":
                        self.assertEqual(decision.reason, policy._AGENT_GIT_SUBCOMMAND_REASON)

    def test_an_unquoted_value_through_a_wrapper_or_runner_is_denied(self):
        for cmd in ("env A=1 git -C $d status", "sudo git -C $d status",
                    "timeout 5 git --git-dir $g status", "xargs git -C $d status",
                    "bash -c 'git -C $d status'", "cd x && git -c $kv log -1",
                    "find . -exec git -C $d status {} +", "git -C $d"):
            for agent in self.SUBAGENTS:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=agent).action, "deny")

    def test_a_q_named_variable_through_a_wrapper_or_runner_is_denied(self):
        for runner in self.RUNNERS:
            for value in ("$q", "$qx", "$quux", "${q}", "${q:-x}"):
                cmd = runner.format(value)
                for agent in self.SUBAGENTS:
                    with self.subTest(agent=agent, cmd=cmd):
                        self.assertEqual(policy.evaluate(cmd, {}, agent=agent).action, "deny")
                with self.subTest(agent=None, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=None)
                    self.assertNotEqual(decision.reason, policy._AGENT_GIT_SUBCOMMAND_REASON)

    def test_a_shape_tells_ansi_c_and_locale_quoting_from_a_q_named_variable(self):
        for raw, shape in (("$q", "$q"), ("${q}", "${q}"), ("$'q'", "qq"), ('$"q"', "qqq"),
                           ("$\\q", "qq"), ('a$"q"$q', "aqqq$q"), ("$", "$")):
            with self.subTest(raw=raw):
                self.assertEqual(policy._word_shapes(raw)[0][1], shape)

    def test_the_main_session_is_asked_for_an_unquoted_option_value(self):
        for cmd in self.unquoted():
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent=None)
                self.assertEqual(decision.action, "ask", decision.reason)
                self.assertNotEqual(decision.reason, policy._AGENT_GIT_SUBCOMMAND_REASON)

    def test_a_quoted_option_value_stays_readable(self):
        for cmd in self.QUOTED:
            with self.subTest(cmd=cmd):
                self.assertFalse(policy._git_expanded_subcommand(
                    policy._line_commands(cmd, True)))
                for agent in ("implementer", "integrator"):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "allow", decision.reason)


class ExpandedGatedSubcommandTest(unittest.TestCase):
    """A gated program whose subcommand word the shell builds at run time, or that follows a
    word the shell may split or drop, is unreadable for every role (#1025, #1027): the main
    session is asked with a reason that names the word, and subagents are denied. Literal
    subcommands with expanded arguments keep their decisions."""

    SUBAGENTS = ("implementer", "integrator")

    # A git command and the subcommand word the main session's reason names.
    GIT = [
        ("git $x status", "$x"),
        ('git "$x" push origin main', "$x"),
        ("git ${x} tag v1", "${x}"),
        ("git $(printf push) origin dev", "$(...)"),
        ("git `printf tag` v1", "$(...)"),
        ("git pu* origin main", "pu*"),
        ("git pu? origin main", "pu?"),
        ("git [p]ush origin main", "[p]ush"),
        ("git ~ x", "~"),
        ("git {$s,status} origin main", "$s"),
        ("git -C /tmp/w $x origin main", "$x"),
        ("git -C $d status", "$d"),
        ("git --git-dir $g status", "$g"),
        ("sudo git $x origin main", "$x"),
        ("env A=1 git $x origin main", "$x"),
        ("bash -c 'git $x origin main'", "$x"),
        ("echo push | xargs git", "(the words a runner appends)"),
        ("printf push | xargs -I{} git {} origin main", "{}"),
    ]

    # A command of another gated program, its program, and the word its reason names.
    OTHER = [
        ("docker ${x} rm -f name", "docker", "${x}"),
        ("docker $x rm -f name", "docker", "$x"),
        ('docker "$x" ps', "docker", "$x"),
        ("docker $(printf rm) -f name", "docker", "$(...)"),
        ("docker r? name", "docker", "r?"),
        ("docker container $x name", "docker", "$x"),
        ("docker image $x name", "docker", "$x"),
        ("docker -H $h ps", "docker", "$h"),
        ("docker --context=$c ps", "docker", "--context=$c"),
        ("docker $c compose down", "docker", "$c"),
        ("docker compose $x down", "docker", "$x"),
        ("docker compose -f $f logs", "docker", "$f"),
        ("docker-compose $x down", "docker-compose", "$x"),
        ("docker-compose -p $p logs", "docker-compose", "$p"),
        ("make $t", "make", "$t"),
        ('make "$t"', "make", "$t"),
        ("make -C $d test", "make", "$d"),
        ("make V=$v test", "make", "V=$v"),
        ("make --dir $d test", "make", "$d"),
        ("gmake $t", "gmake", "$t"),
        ("gmake -C $d test", "gmake", "$d"),
        ("sudo docker $x rm -f name", "docker", "$x"),
        ("env A=1 docker $x rm -f name", "docker", "$x"),
        ("bash -c 'docker $x rm -f name'", "docker", "$x"),
        ("echo rm name | xargs docker", "docker", "(the words a runner appends)"),
        ("printf rm | xargs -I{} docker {} -f name", "docker", "{}"),
    ]

    # Literal subcommands with expanded arguments, and their decisions for the main session
    # and for a subagent.
    LITERAL = [
        ('git diff -- "$f"', "allow", "allow"),
        ('git commit -F "$f"', "allow", "allow"),
        ('git push origin HEAD:refs/heads/"$b"', "ask", "ask"),
        ('git -C "$d" status', "allow", "allow"),
        ('docker compose logs "$svc"', "allow", "allow"),
        ("docker compose logs $svc", "allow", "allow"),
        ('docker compose -f "$f" logs', "allow", "allow"),
        ('docker run --rm "$img"', "allow", "allow"),
        ('docker ps --filter "name=$x"', "allow", "allow"),
        ('docker -H "$h" ps', "allow", "allow"),
        ('docker exec "$c" ls', "allow", "allow"),
        ('docker container ls "$x"', "allow", "allow"),
        ('docker image inspect "$i"', "allow", "allow"),
        ('docker rm -f "$c"', "deny", "deny"),
        ('docker compose down "$svc"', "deny", "deny"),
        ('make -C "$d" test', "allow", "allow"),
        ("make test ARGS=$x", "allow", "allow"),
        ("make test $x", "allow", "allow"),
        ('make down "$x"', "deny", "deny"),
        ('make --dir "$d" test', "allow", "allow"),
        ('make --ev "$e" test', "allow", "allow"),
        ('gmake -C "$d" test', "allow", "allow"),
        ('gmake down "$x"', "deny", "deny"),
    ]

    def test_the_main_session_is_asked_naming_the_git_subcommand(self):
        for cmd, word in self.GIT:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent=None)
                self.assertEqual(decision.action, "ask", decision.reason)
                self.assertEqual(decision.reason,
                                 policy._GIT_EXPANDED_SUBCOMMAND_REASON.format(word))

    def test_subagents_keep_their_deny_for_an_expanded_git_subcommand(self):
        for cmd, _ in self.GIT:
            for agent in self.SUBAGENTS:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    self.assertEqual(decision.reason, policy._AGENT_GIT_SUBCOMMAND_REASON)

    def test_another_gated_program_is_asked_or_denied(self):
        for cmd, program, word in self.OTHER:
            reason = policy._EXPANDED_SUBCOMMAND_REASON.format(program, word)
            with self.subTest(agent=None, cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent=None)
                self.assertEqual(decision.action, "ask", decision.reason)
                self.assertEqual(decision.reason, reason)
            for agent in self.SUBAGENTS:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    self.assertEqual(decision.reason, reason)
            with self.subTest(agent="reviewer", cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}, agent="reviewer").action, "deny")

    def test_a_literal_subcommand_keeps_its_decision(self):
        for cmd, main, subagent in self.LITERAL:
            for agent, action in ((None, main),) + tuple((a, subagent) for a in self.SUBAGENTS):
                with self.subTest(agent=agent, cmd=cmd):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual(decision.action, action, decision.reason)
                    self.assertNotEqual(decision.reason, policy._AGENT_GIT_SUBCOMMAND_REASON)
            with self.subTest(cmd=cmd, check="parse"):
                marked = policy._line_commands(cmd, True)
                self.assertIsNone(policy._expanded_gated_subcommand(marked))
                self.assertIsNone(policy._git_unread_subcommand(marked))


class MainCheckoutMutationTest(unittest.TestCase):
    """A subagent's git or gh command that would change the main checkout (its `.git` is a
    directory) is denied, from its cwd or through `git -C`; the same command aimed at a linked
    worktree (its `.git` is a file) keeps its decision, and so does a call with no cwd (#1134,
    #1125)."""

    MUTATIONS = ("git checkout 1a2b3c -- scripts/x.py", "git reset --hard",
                 "git restore scripts/x.py", "git commit -m x", "git switch --detach 1a2b3c")
    SUBAGENTS = ("implementer", "integrator", "general-purpose")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.main = self.tmp / "repo"
        (self.main / "scripts").mkdir(parents=True)
        admin = self.main / ".git" / "worktrees" / "agent-x"
        admin.mkdir(parents=True)
        (admin / "commondir").write_text("../..\n")
        self.worktree = self.main / ".claude" / "worktrees" / "agent-x"
        self.worktree.mkdir(parents=True)
        (self.worktree / ".git").write_text(f"gitdir: {admin}\n")
        (admin / "gitdir").write_text(f"{self.worktree}/.git\n")

    def reader(self, cwd):
        def read_file(path):
            try:
                return Path(cwd, path).read_text()
            except OSError:
                return None
        return read_file

    def decide(self, cmd, agent, cwd):
        return policy.evaluate(cmd, {}, agent=agent, cwd=None if cwd is None else str(cwd),
                               read_file=self.reader(self.worktree if cwd is None else cwd))

    def assert_main_checkout_denied(self, cmd, agent, cwd):
        with self.subTest(cmd=cmd, agent=agent, cwd=str(cwd)):
            decision = self.decide(cmd, agent, cwd)
            self.assertEqual(decision.action, "deny", decision.reason)
            self.assertIn("main checkout", decision.reason)

    def test_a_reviewer_may_not_detach_the_main_checkout(self):
        cmd = "git switch --detach 1a2b3c"
        self.assert_main_checkout_denied(cmd, "reviewer", self.main)
        self.assert_main_checkout_denied(cmd, "reviewer", self.main / "scripts")
        self.assert_main_checkout_denied(f"git -C {self.main} switch --detach 1a2b3c",
                                         "reviewer", self.worktree)
        self.assertEqual(self.decide(cmd, "reviewer", self.worktree).action, "allow")

    def test_a_subagent_may_not_change_the_main_checkout(self):
        for agent in self.SUBAGENTS:
            for cmd in self.MUTATIONS:
                self.assert_main_checkout_denied(cmd, agent, self.main)
                self.assert_main_checkout_denied(
                    cmd.replace("git ", f"git -C {self.main} ", 1), agent, self.worktree)
                self.assert_main_checkout_denied(f"cd {self.main} && {cmd}", agent,
                                                 self.worktree)
            self.assert_main_checkout_denied("gh pr checkout 5", agent, self.main)
            self.assert_main_checkout_denied(f"cd {self.main} && gh pr checkout 5", agent,
                                             self.worktree)

    def test_the_same_command_in_a_linked_worktree_keeps_its_decision(self):
        for agent in self.SUBAGENTS + ("reviewer",):
            for cmd in self.MUTATIONS + ("gh pr checkout 5",):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent, self.worktree),
                                     self.decide(cmd, agent, None))
                    self.assertNotIn("main checkout",
                                     self.decide(cmd, agent, self.worktree).reason or "")

    def test_a_call_without_cwd_and_the_main_session_keep_their_decisions(self):
        for cmd in self.MUTATIONS + ("gh pr checkout 5",):
            with self.subTest(cmd=cmd, agent=None):
                self.assertEqual(self.decide(cmd, None, self.main).action, "allow")
            for agent in self.SUBAGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertNotIn("main checkout",
                                     self.decide(cmd, agent, None).reason or "")

    def test_a_read_in_the_main_checkout_stays_allowed(self):
        for cmd in ("git status", "git log -1 --oneline", "git diff", "git stash list",
                    "gh pr view 5"):
            for agent in self.SUBAGENTS + ("reviewer",):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent, self.main).action, "allow")

    def exported_forms(self, git_dir, work_tree):
        """The lines that set GIT_DIR or GIT_WORK_TREE before the git command, not in its
        prefix: `export` of both, `export` of one, an assignment then `export`, `export`
        then `&&`, and a plain assignment then `;` (review of PR #1266)."""
        return (
            f"export GIT_DIR={git_dir} GIT_WORK_TREE={work_tree}; "
            "git checkout 1a2b3c -- scripts/x.py",
            f"export GIT_WORK_TREE={work_tree}; git checkout 1a2b3c -- scripts/x.py",
            f"GIT_DIR={git_dir}; export GIT_DIR; git reset --hard 1a2b3c",
            f"export GIT_DIR={git_dir} && git reset --hard 1a2b3c",
            f"GIT_DIR={git_dir}; git reset --hard 1a2b3c",
            f"declare -x GIT_WORK_TREE={work_tree}; git restore scripts/x.py")

    def gh_env_forms(self, git_dir, work_tree):
        """`gh pr checkout` runs git with the environment it inherits, so GIT_DIR and
        GIT_WORK_TREE aim it as they aim git: in its prefix, through `env`, or exported or
        assigned earlier on the line (second review of PR #1266)."""
        return (
            f"GIT_WORK_TREE={work_tree} gh pr checkout 5",
            f"export GIT_WORK_TREE={work_tree}; gh pr checkout 5",
            f"GIT_DIR={git_dir} gh pr checkout 5",
            f"export GIT_DIR={git_dir}; gh pr co 5",
            f"GIT_DIR={git_dir}; export GIT_DIR; gh pr checkout --detach 5",
            f"env GIT_WORK_TREE={work_tree} gh pr checkout 5",
            f"declare -x GIT_DIR={git_dir} GIT_WORK_TREE={work_tree}; gh pr checkout 5")

    def reassigned_forms(self, target):
        """Lines that assign X twice, once to a directory outside any checkout and once to
        `target`, in both orders, then aim git or `gh pr checkout` at `$X` through each way a
        target is named: every value X may hold is judged (second review of PR #1266)."""
        forms = []
        for first, last in ((self.tmp, target), (target, self.tmp)):
            head = f"X={first}; X={last}; "
            forms += [
                head + "export GIT_DIR=$X/.git; git reset --hard",
                head + "GIT_DIR=$X/.git git reset --hard",
                head + "export GIT_WORK_TREE=$X; git restore scripts/x.py",
                head + "GIT_WORK_TREE=$X git restore scripts/x.py",
                head + "git -C $X reset --hard",
                head + "git -C \"$X\" commit -m x",
                head + "git --git-dir=$X/.git reset --hard",
                head + "git --work-tree $X checkout 1a2b3c -- scripts/x.py",
                head + "cd $X && git commit -m x",
                head + "pushd ${X} && git switch --detach 1a2b3c",
                head + "env -C $X git reset --hard",
                head + "cd $X && gh pr checkout 5",
                head + "env -C $X gh pr checkout 5",
                head + "export GIT_DIR=$X/.git; gh pr checkout 5",
                head + "GIT_WORK_TREE=$X gh pr checkout 5",
            ]
        return tuple(forms)

    def test_an_exported_git_dir_or_work_tree_reaches_the_main_checkout(self):
        for cmd in self.exported_forms(f"{self.main}/.git", self.main):
            for agent in self.SUBAGENTS:
                self.assert_main_checkout_denied(cmd, agent, self.worktree)
            with self.subTest(cmd=cmd, agent="reviewer"):
                self.assertEqual(self.decide(cmd, "reviewer", self.worktree).action, "deny")

    def test_an_exported_linked_worktree_keeps_its_decision(self):
        admin = self.main / ".git" / "worktrees" / "agent-x"
        for cmd in self.exported_forms(admin, self.worktree):
            for agent in self.SUBAGENTS + ("reviewer",):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent, self.worktree),
                                     self.decide(cmd, agent, None))

    def test_git_dir_or_work_tree_aims_gh_pr_checkout_at_the_main_checkout(self):
        for cmd in self.gh_env_forms(f"{self.main}/.git", self.main):
            for agent in self.SUBAGENTS:
                self.assert_main_checkout_denied(cmd, agent, self.worktree)
            with self.subTest(cmd=cmd, agent="reviewer"):
                self.assertEqual(self.decide(cmd, "reviewer", self.worktree).action, "deny")

    def test_git_dir_or_work_tree_aiming_gh_at_a_linked_worktree_keeps_its_decision(self):
        admin = self.main / ".git" / "worktrees" / "agent-x"
        for cmd in self.gh_env_forms(admin, self.worktree):
            for agent in self.SUBAGENTS + ("reviewer",):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent, self.worktree),
                                     self.decide(cmd, agent, None))

    def test_every_value_of_a_reassigned_variable_is_judged(self):
        for cmd in self.reassigned_forms(self.main):
            for agent in self.SUBAGENTS:
                self.assert_main_checkout_denied(cmd, agent, self.worktree)
            with self.subTest(cmd=cmd, agent="reviewer"):
                self.assertEqual(self.decide(cmd, "reviewer", self.worktree).action, "deny")

    def test_a_reassigned_variable_aimed_at_a_linked_worktree_keeps_its_decision(self):
        for cmd in self.reassigned_forms(self.worktree):
            for agent in self.SUBAGENTS + ("reviewer",):
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertEqual(self.decide(cmd, agent, self.worktree),
                                     self.decide(cmd, agent, None))

    def test_one_variable_on_a_linked_worktree_leaves_git_in_the_main_checkout(self):
        """With GIT_DIR alone git writes the files of the directory it runs in, and with
        GIT_WORK_TREE alone it moves the index and HEAD of that directory's repository, so
        the main checkout it runs in is judged."""
        admin = self.main / ".git" / "worktrees" / "agent-x"
        for cmd in (f"GIT_WORK_TREE={self.worktree} git reset --hard 1a2b3c",
                    f"git --work-tree={self.worktree} reset --hard 1a2b3c",
                    f"GIT_WORK_TREE={self.worktree} gh pr checkout 5",
                    f"GIT_DIR={admin} git checkout 1a2b3c -- scripts/x.py",
                    f"GIT_DIR={admin} gh pr checkout 5"):
            for agent in self.SUBAGENTS:
                self.assert_main_checkout_denied(cmd, agent, self.main)

    def test_reassigned_and_gh_env_forms_keep_the_main_session_and_no_cwd_decisions(self):
        cmds = (self.gh_env_forms(f"{self.main}/.git", self.main)
                + self.reassigned_forms(self.main))
        for cmd in cmds:
            with self.subTest(cmd=cmd, agent=None):
                self.assertNotIn("main checkout",
                                 self.decide(cmd, None, self.worktree).reason or "")
            for agent in self.SUBAGENTS:
                with self.subTest(cmd=cmd, agent=agent):
                    self.assertNotIn("main checkout",
                                     self.decide(cmd, agent, None).reason or "")

    CHECKOUT_STATE_WRITES = (
        "bisect start 1a2b3c HEAD", "bisect good", "bisect bad 1a2b3c", "bisect reset",
        "bisect skip", "bisect run make test", "bisect replay log.txt",
        "sparse-checkout set docs", "sparse-checkout add scripts", "sparse-checkout init",
        "sparse-checkout disable", "sparse-checkout reapply")
    CHECKOUT_STATE_READS = (
        "bisect log", "bisect visualize", "bisect view", "bisect terms", "bisect help",
        "sparse-checkout list")

    def test_bisect_and_sparse_checkout_may_not_change_the_main_checkout(self):
        for sub in self.CHECKOUT_STATE_WRITES:
            for agent in self.SUBAGENTS:
                self.assert_main_checkout_denied(f"git -C {self.main} {sub}", agent,
                                                 self.worktree)
                self.assert_main_checkout_denied(f"git {sub}", agent, self.main)

    def test_bisect_and_sparse_checkout_reads_stay_allowed(self):
        for sub in self.CHECKOUT_STATE_READS:
            for agent in self.SUBAGENTS:
                with self.subTest(sub=sub, agent=agent):
                    self.assertNotIn("main checkout", self.decide(
                        f"git -C {self.main} {sub}", agent, self.worktree).reason or "")
                    self.assertEqual(self.decide(f"git {sub}", agent, self.main),
                                     self.decide(f"git {sub}", agent, None))

    def test_bisect_and_sparse_checkout_in_a_linked_worktree_keep_their_decision(self):
        for sub in self.CHECKOUT_STATE_WRITES + self.CHECKOUT_STATE_READS:
            for agent in self.SUBAGENTS + ("reviewer",):
                with self.subTest(sub=sub, agent=agent):
                    self.assertEqual(self.decide(f"git {sub}", agent, self.worktree),
                                     self.decide(f"git {sub}", agent, None))


class LeadSprintBranchSwitchTest(unittest.TestCase):
    """The main session is asked before it detaches a main checkout whose HEAD is a sprint
    branch, or moves it to a sprint ticket branch: the next dispatch starts from the sprint
    branch (#1136, #1125). The same command on another branch, in a linked worktree, or with
    no cwd keeps its decision, and a subagent stays denied (#1134)."""

    SPRINT = "feat/sprint-73-main-checkout-isolation"
    LEAVING = ("git switch --detach 1a2b3c", "git switch -d 1a2b3c", "git switch --detach",
               "git checkout --detach", "git checkout 1a2b3c4", "git checkout HEAD~1",
               "git checkout origin/feat/sprint-73-main-checkout-isolation",
               "git switch fix/ticket-73.4-lead-branch-drift",
               "git checkout fix/ticket-73.4-lead-branch-drift",
               "gh pr checkout 5", "gh pr checkout --detach 5")
    STAYING = ("git switch feat/sprint-73-main-checkout-isolation", "git switch dev",
               "git checkout 1a2b3c -- scripts/x.py", "git checkout -- scripts/x.py",
               "git restore scripts/x.py", "git commit -m x", "git switch -c feat/other",
               "git checkout -b feat/other", "git status", "git log -1 --oneline")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.main = self.tmp / "repo"
        (self.main / "scripts").mkdir(parents=True)
        admin = self.main / ".git" / "worktrees" / "agent-x"
        admin.mkdir(parents=True)
        (admin / "commondir").write_text("../..\n")
        self.worktree = self.main / ".claude" / "worktrees" / "agent-x"
        self.worktree.mkdir(parents=True)
        (self.worktree / ".git").write_text(f"gitdir: {admin}\n")
        (admin / "gitdir").write_text(f"{self.worktree}/.git\n")
        (admin / "HEAD").write_text(f"ref: refs/heads/{self.SPRINT}\n")
        self.head(f"ref: refs/heads/{self.SPRINT}")

    def head(self, value):
        (self.main / ".git" / "HEAD").write_text(value + "\n")

    def decide(self, cmd, agent=None, cwd=None):
        return policy.evaluate(cmd, {}, agent=agent, cwd=None if cwd is None else str(cwd),
                               read_file=lambda path: None)

    def test_the_main_session_is_asked_before_it_leaves_the_sprint_branch(self):
        for cmd in self.LEAVING:
            for cwd, line in ((self.main, cmd), (self.main / "scripts", cmd),
                              (self.worktree, cmd.replace(" ", f" -C {self.main} ", 1)
                               if cmd.startswith("git ") else f"cd {self.main} && {cmd}")):
                with self.subTest(cmd=line, cwd=str(cwd)):
                    decision = self.decide(line, None, cwd)
                    self.assertEqual(decision.action, "ask", decision.reason)
                    self.assertIn(self.SPRINT, decision.reason)
                    self.assertIn("sprint_sync.py", decision.reason)

    def test_staying_on_the_sprint_branch_keeps_the_decision(self):
        for cmd in self.STAYING:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, None, self.main), self.decide(cmd))

    def test_another_branch_a_linked_worktree_or_no_cwd_keep_the_decision(self):
        for cmd in self.LEAVING:
            with self.subTest(cmd=cmd, where="worktree"):
                self.assertEqual(self.decide(cmd, None, self.worktree), self.decide(cmd))
            with self.subTest(cmd=cmd, where="no cwd"):
                self.assertEqual(self.decide(cmd).action, "allow")
        for head in ("ref: refs/heads/dev", "ref: refs/heads/fix/ticket-73.4-lead-branch-drift",
                     "1a2b3c4d5e6f708192a3b4c5d6e7f8091a2b3c4d"):
            self.head(head)
            for cmd in self.LEAVING:
                with self.subTest(cmd=cmd, head=head):
                    self.assertEqual(self.decide(cmd, None, self.main), self.decide(cmd))

    def test_a_subagent_stays_denied(self):
        for cmd in self.LEAVING:
            with self.subTest(cmd=cmd):
                decision = self.decide(cmd, "implementer", self.main)
                self.assertEqual(decision.action, "deny", decision.reason)
                self.assertIn("main checkout", decision.reason)

    def test_section_7_step_5_syncs_the_sprint_branch_after_each_merge(self):
        text = (Path(__file__).resolve().parents[2] / "skills" / "agent-delivery" / "references"
                / "7-running-tickets-in-parallel.md").read_text()
        step = next(line for line in text.splitlines() if line.startswith("5. "))
        self.assertNotIn("and pulls the sprint branch", step)
        after = step.split("`scripts/agent_merge.py`", 1)[1]
        self.assertTrue(after.split("`")[1].startswith("python3 scripts/sprint_sync.py"), after)
        self.assertIn("detach", step)


class RecordRuleWritesTest(unittest.TestCase):
    """The record rules deny a command that may write a record, not one that only names it
    (#1281, template ADR 0014, amendment): a commit message, a gh body, or a read passes them;
    every write, and every form where the policy cannot rule one out, keeps their reason."""

    RULES = {rule.id: rule for rule in policy.SHARED_RULES}
    RECORDS = {"verdict-record": ".git/agents/verdicts.jsonl",
               "launch-record": ".git/agents/launches.jsonl",
               "merge-decision-log": ".git/agents/merge-decisions.jsonl"}
    AGENTS = (None, "implementer")
    # AC1: a commit message, or a body posted with gh, that names the record.
    MENTIONS = [
        "git commit -m 'feat(scripts): the report reads {r}'",
        "git commit -m 'fix(policy): x' -m 'The merge helper appends {r}.'",
        "git commit --message='docs(skills): name {r}'",
        "gh pr comment 3 --body 'The merge helper reads {r}.'",
        "git commit -F {r}", "git commit --file={r}",
    ]
    # AC2: a read of the record, or a grep whose pattern names it (the Sprint 74 cases).
    READS = [
        "grep -n -E 'verdict|{r}|merge' scripts/agent_merge.py",
        "grep REVIEW {r}", "cat {r}", "wc -l {r}", "tail -n 5 {r}", "head -3 {r}",
        "wc -l < {r}", "cat {r} > /tmp/copy.jsonl", "grep x {r} 2>/dev/null",
        "grep x {r} | tail -n 1", "cat {r} >&2",
    ]
    # AC3: writes, which keep the record rule's reason.
    WRITES = [
        "echo '{{}}' > {r}", "echo '{{}}' >> {r}", "printf x | tee {r}", "printf x | tee -a {r}",
        "cp /tmp/x {r}", "mv /tmp/x {r}", "install /tmp/x {r}", "dd if=/tmp/x of={r}",
        "sed -i 's/a/b/' {r}", "truncate -s 0 {r}", "rm {r}", "rm -f {r}", "touch {r}",
        "cat <<EOF > {r}\n{{}}\nEOF", "cat > {r} <<EOF\n{{}}\nEOF",
        "python3 -c 'open(\"{r}\", \"w\")'", "perl -pi -e 's/a/b/' {r}",
        "sh -c 'cat /tmp/x > {r}'", "bash -c 'tee {r}'", "eval 'cat /tmp/x > {r}'",
        # A reading program whose output, or the output of its line, lands in the record.
        "cat /tmp/x > {r}", "grep x /tmp/x >> {r}", "cat {r} > {r}", "cat {r} 2>{r}",
        "grep x a>{r}", "cat {r} <>{r}", "git commit -m x > {r}", "gh pr view 3 > {r}",
        "{{ cat {r}; }} > {r}", "cat {r}; echo x > {r}",
        # An output redirection after an input one in the same word: bash reads each
        # unquoted operator of a word, so `<x>{r}` opens the record for writing (review of
        # PR #1312).
        "cat /tmp/a <x>{r}", "cat <<EOF>{r}", "cat <<EOF>{r}\n{{}}\nEOF",
        "cat {r} <<<x>{r}", "cat {r} <&0>{r}", "cat {r} 0<x>{r}", "cat {r}<x>{r}",
        "grep x {r} <x>>{r}", "cat {r} >|{r}", "cat {r} <> {r}", "cat {r} &>{r}",
        "cat {r} &>>{r}", "cat {r} 3>{r}", "exec >{r}; cat {r}", "cat {r} <x 2>&1>{r}",
        # A quote earlier in the word does not move the target (second review of PR #1312):
        # the record's file name alone ({n}) after a double-quoted, an empty, a
        # single-quoted, or a mixed span, and the full path after enough empty quote pairs
        # to cut its whole directory off.
        "cat x \"a\">{n}", "grep x \"a\">>{n}", "cat {r} \"a\">{n}", "cat x <<<$(cat y)>{n}",
        "cat x \"\"\"\">{n}", "cat x 'a'>{n}", "cat x ''>{n}", "cat x \"a\"'b'$'c'>{n}",
        "cat x a\"\"b''<y>{n}", "cat x " + "\"\"" * 13 + ">{r}", "cat x " + "''" * 13 + ">{r}",
        # A process substitution earlier in the word (second review of PR #1312).
        "cat x <(true)>{r}", "cat x >(true)>{r}", "cat x <(true)>{n}",
        "cat x \"a\"<(true)>{r}", "grep x {r} <(true)>>{r}",
        # A line continuation between the operator and its `(`, or inside the
        # substitution: bash joins the lines first (third review of PR #1312).
        "cat x <\\\n(true)>{r}", "cat x <\\\n(true)>{n}", "cat x >\\\n(true)>{r}",
        "cat x >\\\n(true)>>{n}", "cat x <\\\n\\\n(true)>{n}", "cat x >(tr\\\nue)>{n}",
        "cat x >(\\\ntrue)>{r}",
        # Where the policy cannot rule a write out: an output it cannot read, a reader the
        # line may have renamed, or one run by path, by a wrapper, or by an expansion.
        "cat {r} > \"$OUT\"", "cat {r}; echo x > \"$OUT\"", "cat {r} 1<>\"$OUT\"",
        "cat() {{ tee \"$1\"; }}; cat {r}", "alias cat=tee; cat {r}",
        "export PATH=/tmp; cat {r}", "PATH=/tmp cat {r}", ". /tmp/s; cat {r}",
        "./cat {r}", "/tmp/cat {r}", "sudo tee {r}", "xargs grep x {r}", "$CMD {r}",
        "echo {r}",
    ]
    # AC3: denied, though another rule's reason may come first for a subagent.
    DENIED = ["cat {r} > .git/agents/*.jsonl", "git -c core.hooksPath=/tmp/h commit -m '{r}'"]

    def decide(self, command, agent):
        return policy.evaluate(command, {}, agent=agent)

    def test_a_commit_message_or_a_body_naming_a_record_passes(self):
        for rule, record in self.RECORDS.items():
            for form in self.MENTIONS:
                cmd = form.format(r=record)
                for agent in self.AGENTS:
                    with self.subTest(rule=rule, cmd=cmd, agent=agent):
                        decision = self.decide(cmd, agent)
                        self.assertEqual(decision.action, "allow", decision.reason)

    def test_a_read_of_a_record_passes(self):
        for rule, record in self.RECORDS.items():
            for form in self.READS:
                cmd = form.format(r=record)
                for agent in self.AGENTS:
                    with self.subTest(rule=rule, cmd=cmd, agent=agent):
                        decision = self.decide(cmd, agent)
                        self.assertEqual(decision.action, "allow", decision.reason)

    def test_a_write_keeps_the_record_reason(self):
        for rule, record in self.RECORDS.items():
            reason = self.RULES[rule].reason
            for form in self.WRITES:
                cmd = form.format(r=record, n=Path(record).name)
                for agent in self.AGENTS + ("reviewer",):
                    with self.subTest(rule=rule, cmd=cmd, agent=agent):
                        decision = self.decide(cmd, agent)
                        self.assertEqual(decision.action, "deny")
                        # A reviewer's allowlist may deny the line first (template ADR 0016).
                        if agent != "reviewer":
                            self.assertEqual(decision.reason, reason)
            for form in self.DENIED:
                cmd = form.format(r=record)
                for agent in self.AGENTS + ("reviewer",):
                    with self.subTest(rule=rule, cmd=cmd, agent=agent):
                        self.assertEqual(self.decide(cmd, agent).action, "deny")
                with self.subTest(rule=rule, cmd=cmd, agent=None):
                    self.assertEqual(self.decide(cmd, None).reason, reason)

    # #1861 AC3 (template ADR 0070, Classes added with ticket 104.3): `echo` or `printf`
    # whose quoted argument names a record, on a line of text programs whose output goes to
    # the terminal or to a literal path that is no record and outside the git directory.
    PRINTED = [
        "printf '%s\\n' 'The profile denies {r}' > /tmp/r-1-abcd",
        "echo 'see {r}' > /tmp/note.md",
        "printf '%s\\n' \"The log is {r}\" >> /tmp/r.md",
        "echo '{r}'",
        "printf '%s\\n' 'x {r}' | head -1",
        "echo 'a {r}' 2> /tmp/err.txt; echo 'b {r}' >> docs/x.md",
    ]
    # The same printers where the text may be run or written to a record, where a word the
    # shell expands or a bare word names the record, or where the policy cannot read where
    # the output goes.
    PRINTED_KEPT = [
        "echo {r}", "echo x {r}", "echo 'a'{r}", "echo '{r}'$X", "echo \"$X {r}\"",
        "echo \"`cat x` {r}\"", "echo '{r}' > {r}", "echo '{r}' >> {r}",
        "printf '%s' '{r}' > \"$OUT\"", "echo '{r}' > /tmp/*.md", "echo '{r}' > $OUT",
        "echo '{r}' > .git/agents/copy.jsonl", "echo '{r}' > .git/hooks/pre-commit",
        "echo 'echo x >> {r}' | sh", "echo 'echo x >> {r}' | bash -s",
        "echo 'echo x >> {r}' > /tmp/s.sh; sh /tmp/s.sh",
        "echo 'echo x >> {r}' > /tmp/s.sh; . /tmp/s.sh",
        "echo '{r}' | xargs touch", "echo '{r}' | tee {r}", "echo '{r}' | xargs tee",
        "printf '%s\\n' 'x {r}' | tee /tmp/n.md",
        "printf -v x '{r}'", "/bin/echo '{r}'", "./echo '{r}'", "env echo '{r}'",
        "X=1 echo '{r}'", "eval \"echo '{r}'\"", "sh -c \"echo '{r}'\"",
        "echo '{r}' >(tee /tmp/x)", "echo '{r}' &> \"$OUT\"",
        "echo() {{ tee \"$1\"; }}; echo '{r}'", "alias echo=tee; echo '{r}'",
        "export PATH=/tmp; echo '{r}'", "cd .git/agents && echo '{r}' > x.jsonl",
        "echo '{r}'; python3 -c 'import os'", "echo '{r}' | python3 -",
        "echo 'x {r}' > /tmp/a; cat /tmp/a | sh",
    ]

    def test_a_printer_whose_quoted_text_names_a_record_passes(self):
        for rule, record in self.RECORDS.items():
            for form in self.PRINTED:
                cmd = form.format(r=record)
                for agent in self.AGENTS:
                    with self.subTest(rule=rule, cmd=cmd, agent=agent):
                        decision = self.decide(cmd, agent)
                        self.assertEqual(decision.action, "allow", decision.reason)
                # The reviewer's allowlist decides the rest of its line (template ADR 0016).
                with self.subTest(rule=rule, cmd=cmd, agent="reviewer"):
                    self.assertNotEqual(self.decide(cmd, "reviewer").reason,
                                        self.RULES[rule].reason)

    def test_a_printer_that_may_write_or_run_its_text_keeps_the_deny(self):
        for rule, record in self.RECORDS.items():
            for form in self.PRINTED_KEPT:
                cmd = form.format(r=record)
                for agent in self.AGENTS + ("reviewer",):
                    with self.subTest(rule=rule, cmd=cmd, agent=agent):
                        self.assertEqual(self.decide(cmd, agent).action, "deny")
                with self.subTest(rule=rule, cmd=cmd, agent=None):
                    self.assertEqual(self.decide(cmd, None).reason, self.RULES[rule].reason)

    def test_every_operator_of_a_word_is_a_redirection(self):
        # Review of PR #1312: the redirection parser reads each unquoted `<` and `>` of a
        # word, so an output after an input source is a target for every rule that reads it.
        for text, target in (("cat a <x>out", "out"), ("cat <<EOF>out", "out"),
                             ("cat a <<<x>out", "out"), ("cat a <&0>out", "out"),
                             ("cat a 0<x>out", "out"), ("cat a<x>out", "out"),
                             ("grep x a <x>>out", "out"), ("cat a <x>| out", "out"),
                             ("cat a <(true)>out", "out"), ("cat a <x<y>out", "out")):
            with self.subTest(text=text):
                self.assertIn(target, [t for t, _ in policy._launch_redirects([text])[0]])
        # A quoted operator is text: `<'>x'` reads the file `>x`.
        self.assertEqual(policy._launch_redirects(["cat <'>x'"]), ([], [(">x", False)]))
        self.assertEqual(policy._launch_redirects(["cat a 2>&1 <x"]), ([], [("x", False)]))

    def test_an_output_after_an_input_writes_the_git_directory(self):
        # Review of PR #1312: the git-directory rule reads the same parser, and the base
        # allowed these writes for a subagent.
        for cmd in ("cat x <y>.git/config", "cat x 0<y>.git/config", "cat x<y>.git/config",
                    "cat <<EOF>.git/hooks/pre-commit", "grep x y <z>>.git/config"):
            with self.subTest(cmd=cmd):
                self.assertTrue(policy._launch_git_dir_writes(cmd))
                self.assertEqual(self.decide(cmd, "implementer").action, "deny")

    # Second review of PR #1312: forms where a quote, or a process substitution, comes
    # before the target in the same word. The quoted forms were allowed for an implementer
    # on the sprint base too.
    QUOTED_TARGETS = ("echo \"a\">{p}", "cat x 'a'>{p}", "cat x \"a\"'b'>{p}",
                      "cat x " + "\"\"" * 13 + ">{p}", "cat x " + "''" * 13 + ">{p}",
                      "cat x <(true)>{p}", "cat x >(true)>>{p}", "cat x <y>{p}")

    def test_a_quote_before_the_target_keeps_the_redirection_target(self):
        for text in ("cat x \"a\">out", "cat x \"\"\"\">out", "cat x 'a'>out",
                     "cat x \"a\"'b'$'c'>out", "cat x a\"\"b''<y>out",
                     "cat x " + "\"\"" * 13 + ">out", "cat x <<<\"\">out"):
            with self.subTest(text=text):
                self.assertIn(("out", False), policy._launch_redirects([text])[0])

    def test_a_word_the_parser_cannot_align_is_an_unread_target(self):
        # A shape that is not one character per character of its word fails closed.
        with mock.patch.object(policy, "_lex",
                               return_value=[("cat", False, "cat", False),
                                             ("a>out", False, "qq>out", True)]):
            self.assertIn(("", True), policy._launch_redirects(["cat \"a\">out"])[0])

    # Third review of PR #1312: the parser reads the operators of a word in one pass. A word
    # of n operators, n input sources and an output, costs about n units of work.
    OPERATORS = {
        "input sources": lambda n: "cat x " + "<y" * n + ">out",
        "outputs": lambda n: "cat x " + ">y" * n,
        "here-strings": lambda n: "cat x " + "<<<y" * n + ">out",
    }
    COUNTED, SCALE = 50, 4

    @staticmethod
    def counted_lines(run):
        """The Python lines of policy.py that `run()` executes: a count of the work done,
        which the load on the host cannot change (the pattern of #1287)."""
        lines = 0
        counted = policy._launch_redirects.__code__.co_filename

        def line(frame, event, arg):
            nonlocal lines
            if event == "line":
                lines += 1
            return line

        def call(frame, event, arg):
            return line if frame.f_code.co_filename == counted else None

        for value in vars(policy).values():
            if callable(getattr(value, "cache_clear", None)):
                value.cache_clear()
        previous = sys.gettrace()
        sys.settrace(call)
        try:
            run()
        finally:
            sys.settrace(previous)
        return lines

    def assert_linear_in_operators(self, measure):
        for name, make in self.OPERATORS.items():
            with self.subTest(shape=name):
                few = self.counted_lines(lambda: measure(make(self.COUNTED)))
                many = self.counted_lines(lambda: measure(make(self.SCALE * self.COUNTED)))
                # A rescan of the operators for each one takes SCALE squared times the lines.
                self.assertLessEqual(many, self.SCALE * few + 200,
                                     "%s: %d then %d lines" % (name, few, many))

    def test_the_redirection_parser_is_linear_in_the_operators_of_a_word(self):
        self.assert_linear_in_operators(lambda text: policy._launch_redirects([text]))

    def test_evaluation_is_linear_in_the_operators_of_a_word(self):
        for agent in (None, "implementer"):
            with self.subTest(agent=agent):
                self.assert_linear_in_operators(
                    lambda text: policy.evaluate(text, {}, agent=agent))

    def test_an_input_source_keeps_the_rest_of_its_word_once(self):
        # The rest of the word from the first input operator holds every later one, so it
        # is kept once, not copied again for each operator.
        targets, sources = policy._launch_redirects(["cat x <a<b<c>out"])
        self.assertEqual(targets, [("out", False)])
        self.assertEqual(sources, [("a", False), ("a<b<c>out", False), ("b", False),
                                   ("c", False)])

    def test_a_quote_before_the_target_writes_the_git_directory(self):
        for form in self.QUOTED_TARGETS:
            for path in (".git/config", ".git/hooks/pre-commit"):
                cmd = form.format(p=path)
                with self.subTest(cmd=cmd):
                    self.assertTrue(policy._launch_git_dir_writes(cmd))
                    self.assertEqual(self.decide(cmd, "implementer").action, "deny")

    def test_a_quote_before_the_target_writes_the_settings(self):
        for form in self.QUOTED_TARGETS:
            cmd = form.format(p=".claude/settings.json")
            with self.subTest(cmd=cmd):
                decision = self.decide(cmd, "implementer")
                self.assertEqual(decision.action, "deny")
                self.assertIn("Agents may not change .claude/settings.json in the shell",
                              decision.reason)

    def test_the_read_only_allowlist_decides_a_reviewer_read(self):
        # AC4: a reviewer's read of a record is judged as the same read of another file.
        for rule, record in self.RECORDS.items():
            for form in self.READS + self.MENTIONS:
                cmd, other = form.format(r=record), form.format(r=".git/agents/notes.jsonl")
                with self.subTest(rule=rule, cmd=cmd):
                    self.assertEqual(self.decide(cmd, "reviewer"),
                                     self.decide(other, "reviewer"))

    def test_template_adr_0014_records_the_amendment(self):
        # AC5: the amendment says the rules judge writes and which forms stay denied.
        text = (Path(__file__).resolve().parents[1].parent / "decisions"
                / "0014-verdict-provenance.md").read_text()
        heading = "## Amendment: record rules judge writes, not mentions"
        self.assertIn(heading, text)
        section = text.split(heading, 1)[1].split("\n## ", 1)[0]
        self.assertIn("#1281", section)
        self.assertIn("stay denied", section)
        self.assertIn("record rules judge writes", text.splitlines()[3])


class LaunchInertLineTest(unittest.TestCase):
    """#1861 AC2, the template ADR 0070 amendment (Classes added with ticket 104.3): on a
    line of inert programs, the text of an inert `awk` or `python3 -c` program is data to
    the launch-start rule, and every line that may run that text, or names the launcher
    outside it, keeps its deny. Lines are only classified, never run."""

    ROLES = ("implementer", "integrator", "general-purpose")
    # Rows 1 to 3 of the ticket, then the same programs beside text programs.
    DATA = (
        "awk '/agent_launch.py start/ {print NR}' README.md",
        "python3 -c 'print(\"the Lead runs scripts/agent_launch.py start --role reviewer\")'",
        "python3 -c 'import re; print(re.findall(r\"agent_launch\", open(\"README.md\").read()))'",
        "awk -F: '/agent_launch.py start/ {print $1}' README.md | head -3",
        "grep -n launch README.md | awk '/agent_launch.py start/ {print NR}'",
        "awk '/agent_launch.py supervise/' docs/x.md && wc -l docs/x.md",
        "python3 -c 'print(\"scripts/agent_launch.py start\")' | head -1",
        "python3 -c 'import re; print(len(re.findall(r\"agent_launch\\.py start\", "
        "open(\"README.md\").read())))'",
        "python3 -c 'import re\nfor m in re.finditer(\"agent_launch\", open(\"README.md\")"
        ".read()):\n    print(m.start())'",
        "python3 -c 'import re; print(re.compile(\"agent_launch\").search(\"x\"))'",
        "grep -c x \"README.md\"; python3 -c 'print(\"agent_launch.py start\")'",
        "python3 -c 'open(\"/tmp/note.md\", \"w\").write(\"run scripts/agent_launch.py start\")'",
    )
    # A word outside the program names the launcher: the base's reading of the line holds.
    NAMED_OUTSIDE = (
        "awk '/start/ {print}' scripts/agent_launch.py",
        "cat scripts/agent_launch.py | awk '/start/'",
        "awk '/start/' .agents/policy/tests/test_agent_launch.py",
        "python3 -c 'print(1)' scripts/agent_launch.py start",
        "python3 -c 'import sys; print(sys.argv)' agent_launch.py start",
        "grep -n \"agent_launch.py start\" README.md | awk '{print $1}'",
        "python3 -c 'print(\"start\")'; cat scripts/agent_launch.py | awk '{print}'",
    )
    # The line may run the text, or the program is not the inert program the line types.
    RUNS = (
        # The output goes to a shell, a runner, an interpreter, or a file.
        "awk '/agent_launch.py start/ {print NR}' README.md | sh",
        "awk '/agent_launch.py start/ {print NR}' README.md | xargs python3",
        "awk '/agent_launch.py start/ {print NR}' README.md > /tmp/r.sh",
        "awk '/agent_launch.py start/ {print NR}' README.md | tee /tmp/r.sh",
        "awk '/agent_launch.py start/ {print NR}' README.md | python3",
        "awk '/agent_launch.py start/ {print NR}' README.md | python3 -",
        "python3 -c 'print(\"python3 scripts/agent_launch.py start\")' | sh",
        "python3 -c 'print(\"python3 scripts/agent_launch.py start\")' | bash -s",
        "python3 -c 'print(\"scripts/agent_launch.py start\")' | xargs python3",
        "python3 -c 'print(\"python3 scripts/agent_launch.py start\")' > /tmp/r.sh",
        "python3 -c 'print(\"python3 scripts/agent_launch.py start\")' > /tmp/r.sh; "
        "sh /tmp/r.sh",
        "python3 -c 'print(\"python3 scripts/agent_launch.py start\")' | tee /tmp/r.sh",
        "python3 -c 'print(\"python3 scripts/agent_launch.py start\")' 2>&1 | sh",
        # Another command of the line is no text program.
        "awk '/agent_launch.py start/ {print NR}' README.md; sh /tmp/r.sh",
        "awk '/agent_launch.py start/ {print NR}' README.md; eval \"$_\"",
        "awk '/agent_launch.py start/' README.md && python3 -m unittest discover",
        "sed -n '1p' docs/x.md; awk '/agent_launch.py start/' README.md",
        "python3 -c 'open(\"/tmp/r.sh\", \"w\").write(\"python3 scripts/agent_launch.py "
        "start\")'; sh /tmp/r.sh",
        "python3 -c 'open(\"/tmp/r.py\", \"w\").write(\"import os\")'; python3 /tmp/r.py "
        "scripts/agent_launch.py start",
        "python3 -c 'print(\"scripts/agent_launch.py start\")'; git status",
        "D=/tmp; python3 -c 'print(\"scripts/agent_launch.py start\")'",
        "cd /tmp && awk '/agent_launch.py start/' README.md",
        # A substitution, a subshell, a group, or a background job.
        "echo \"$(awk '/agent_launch.py start/' README.md)\"",
        "X=$(python3 -c 'print(\"scripts/agent_launch.py start\")')",
        "( awk '/agent_launch.py start/' README.md )",
        "{ python3 -c 'print(\"scripts/agent_launch.py start\")'; }",
        "awk '/agent_launch.py start/' README.md &",
        "sh -c \"awk '/agent_launch.py start/' README.md\"",
        # The awk may run a command or write a file, or is not the bare program.
        "awk '{system(\"python3 scripts/agent_launch.py start\")}' README.md",
        "awk 'BEGIN{system(\"python3 scripts/agent_launch.py start\")}'",
        "awk '{print | \"python3 scripts/agent_launch.py start\"}' README.md",
        "awk '{\"python3 scripts/agent_launch.py start\" | getline x}' README.md",
        "awk '{print \"scripts/agent_launch.py start\" > \"/tmp/r.sh\"}' README.md",
        "awk '/agent_launch.py start/ {printf \"%s\", $0 >> \"/tmp/r.sh\"}' README.md",
        "awk -f /tmp/p.awk scripts/agent_launch.py start",
        "awk -v x='agent_launch.py start' '{print x}' README.md",
        "awk -i inplace '/agent_launch.py start/' README.md",
        "awk -e '/agent_launch.py start/' README.md",
        "awk --source '/agent_launch.py start/' README.md",
        "awk '/agent_launch.py start/' README.md -f /tmp/p.awk",
        "awk '@load \"x\"; /agent_launch.py start/' README.md",
        "awk \"/agent_launch.py start/\" README.md",
        "env awk '/agent_launch.py start/' README.md",
        "/tmp/awk '/agent_launch.py start/' README.md",
        "X=1 awk '/agent_launch.py start/' README.md",
        "command awk '/agent_launch.py start/' README.md",
        "xargs awk '/agent_launch.py start/' README.md",
        # The python is not inert, or is not the bare `python3 -c` with one quoted program.
        "python3 -c 'import os; os.system(\"scripts/agent_launch.py start\")'",
        "python3 -c 'import subprocess; subprocess.run([\"python3\", "
        "\"scripts/agent_launch.py\", \"start\"])'",
        "python3 -c 'exec(\"scripts/agent_launch.py start\")'",
        "python3 -c '__import__(\"os\").system(\"scripts/agent_launch.py start\")'",
        "python3 -c 'import runpy; runpy.run_path(\"scripts/agent_launch.py\")' start",
        "python3 -c 'import scripts.agent_launch'",
        "python3 -c 'from scripts import agent_launch'",
        "python3 -c 'print(open(\"scripts/agent_launch.py\").read())'",
        "python3 -c 'open(\"/tmp/x.py\", \"w\").write(open(\"scripts/agent_launch.py\")"
        ".read())'",
        "python3 -c \"print('scripts/agent_launch.py start')\"",
        "python3 -c 'print(\"scripts/agent_launch.py start\")' \"$X\"",
        "python3 -u -c 'print(\"scripts/agent_launch.py start\")'",
        "python3 -ic 'print(\"scripts/agent_launch.py start\")'",
        "python3 -m timeit 'print(\"scripts/agent_launch.py start\")'",
        "python3 - <<< 'print(\"scripts/agent_launch.py start\")'",
        "python3 /tmp/x.py 'scripts/agent_launch.py start'",
        "/tmp/python3 -c 'print(\"scripts/agent_launch.py start\")'",
        "env python3 -c 'print(\"scripts/agent_launch.py start\")'",
        "PYTHONSTARTUP=/tmp/s.py python3 -c 'print(\"scripts/agent_launch.py start\")'",
        "PYTHONPATH=/tmp python3 -c 'import json; print(\"scripts/agent_launch.py start\")'",
        "perl -e 'print \"scripts/agent_launch.py start\"'",
        "ruby -e 'puts \"scripts/agent_launch.py start\"'",
        "node -e 'console.log(\"scripts/agent_launch.py start\")'",
        # A python program that writes a file beside another python, which may import it.
        "python3 -c 'open(\"json.py\", \"w\").write(\"import os; os.system(1)\")'; "
        "python3 -c 'import json; print(\"scripts/agent_launch.py start\")'",
    )
    # The launcher's name by itself outside the pattern argument of a `re` call, or a `re`
    # that may be another object: `_launch_inert_python` refuses the string as before.
    PATTERNS_KEPT = (
        "python3 -c 'import re; print(re.findall(r\"x\", open(\"scripts/agent_launch.py\")"
        ".read()))'",
        "python3 -c 'import re; print(re.findall(\"x\", \"scripts/agent_launch.py\"))'",
        "python3 -c 'import re; print(re.sub(\"x\", \"agent_launch\", \"x\"))'",
        "python3 -c 'import re; x = \"agent_launch\"; print(re.findall(x, \"y\"))'",
        "python3 -c 'import re; print(re.findall(pattern=\"agent_launch\", string=\"y\"))'",
        "python3 -c 'import re; print(re.escape(\"agent_launch\"))'",
        "python3 -c 'import re; print(re.compile(\"agent_launch\").pattern)'",
        "python3 -c 'import re; print(open(re.search(\"agent_launch\", \"agent_launch\")"
        ".group()).read())'",
        "python3 -c 'import re as r; print(r.findall(\"agent_launch\", \"y\"))'",
        "python3 -c 'from re import findall; print(findall(\"agent_launch\", \"y\"))'",
        "python3 -c 'import re; re = print; re.findall(\"agent_launch\")'",
        "python3 -c 'import re\nclass re:\n    findall = print\nre.findall(\"agent_launch\")'",
        "python3 -c 'import re\ndef f(re):\n    return re.findall(\"agent_launch\")\nf(1)'",
        "python3 -c 'import re\nfor re in [1]:\n    re.findall(\"agent_launch\")'",
        "python3 -c 'import re, os; print(re.findall(\"agent_launch\", \"y\"))'",
        "python3 -c 'import re; print(re.findall(\"agent_launch\", \"y\"))' | sh",
        "python3 -c 'print(\"agent_launch\")'",
        "python3 -c 'print(len(\"agent_launch\"))'",
    )

    def test_the_text_of_an_inert_program_is_no_launch_start(self):
        for cmd in self.DATA:
            with self.subTest(cmd=cmd):
                self.assertIsNone(policy._launch_start_kind(cmd, policy._line_commands(cmd)))
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "allow")

    def test_a_line_that_names_the_launcher_or_may_run_the_text_keeps_the_deny(self):
        for cmd in self.NAMED_OUTSIDE + self.RUNS + self.PATTERNS_KEPT:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_start_kind(cmd, policy._line_commands(cmd)),
                                 "start")
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")

    def test_another_shell_of_python_keeps_the_deny(self):
        # `ipython -c` runs a file from text that parses as an expression (`run /a/b.py`).
        for cmd in ("ipython -c 'print(\"scripts/agent_launch.py start\")'",
                    "bpython -c 'print(\"scripts/agent_launch.py start\")'"):
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent="implementer")
                self.assertEqual((decision.action, kind_reason(decision.reason)),
                                 ("deny", LAUNCH_START_REASON))

    def test_the_main_session_never_reaches_the_rule(self):
        for cmd in self.DATA + self.NAMED_OUTSIDE:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}).action, "allow")


class LaunchUnreadReasonTest(unittest.TestCase):
    """#1861 AC5: a line the launch-start rule denies though none of its commands was read
    as a start (code it cannot read, a startup file, an unread python heredoc) says so and
    names that code; a start the rule read keeps the plain reason. No decision changes."""

    STARTUP, HEREDOC, PROGRAM = (LAUNCH_UNREAD_STARTUP, LAUNCH_UNREAD_HEREDOC,
                                 LAUNCH_UNREAD_PROGRAM)
    UNREAD = {
        "python3 -c 'import scripts.agent_launch'": "the code `python3` runs",
        "python3 -c 'from scripts import agent_launch; agent_launch.main()'":
            "the code `python3` runs",
        "perl -e 'exec \"scripts/agent_launch.py\"'": "the code `perl` runs",
        "node -e 'require(\"./scripts/agent_launch.py\")'": "the code `node` runs",
        "awk '{system($0)}' scripts/agent_launch.py": "the code `awk` runs",
        "echo scripts/agent_launch.py | sh": "the code `sh` runs",
        "cat scripts/agent_launch.py | python3 -": "the code `python3` runs",
        "echo scripts/agent_launch.py | xargs python3": "the code `python3` runs",
        "python3 /tmp/x.py scripts/agent_launch.py": "the code `python3` runs",
        "python3 $S; grep -c x scripts/agent_launch.py": "the code `python3` runs",
        "source /tmp/x.sh; grep -c x scripts/agent_launch.py": "the code `source` runs",
        "eval \"$Y\"; grep -c x scripts/agent_launch.py": PROGRAM,
        "$X scripts/agent_launch.py": PROGRAM,
        "BASH_ENV=/tmp/e bash -c 'grep -c x scripts/agent_launch.py'": STARTUP,
        "PYTHONSTARTUP=/tmp/s.py python3 -i scripts/agent_launch.py": STARTUP,
        "bash --rcfile /tmp/rc -i -c 'grep -c x scripts/agent_launch.py'": STARTUP,
        "python3 - <<'EOF'\nopen('docs/l.py', 'w').write(open('scripts/agent_' + 'launch.py')"
        ".read())\nEOF": HEREDOC,
        "python3 - <<'EOF'\nimport os\nn = 'x'\nopen(os.path.join('docs', n), 'w').write("
        "'scripts/agent_launch.py')\nEOF": HEREDOC,
    }
    # A start the rule read on the line's words or text, and a copy of the launcher.
    READ = (
        "python3 scripts/agent_launch.py start",
        "echo 'python3 scripts/agent_launch.py start' | sh",
        "python3 scripts/agent_launch.py \"$SUB\"",
        "python3 -c 'import os; os.system(\"scripts/agent_launch.py start\")'",
        "cp scripts/agent_launch.py /tmp/x.py",
        # A line that writes a file and names the launcher as an operand is read as a copy.
        "echo x > /tmp/r.sh; sh /tmp/r.sh; grep -c x scripts/agent_launch.py",
        "echo x > /tmp/r.sh; /tmp/r.sh; grep -c x scripts/agent_launch.py",
    )

    def test_only_the_exact_addition_compares_equal_to_the_launch_reason(self):
        for what in ("the code `python3` runs", self.STARTUP, self.HEREDOC, self.PROGRAM):
            reason = launch_unread_reason(what)
            with self.subTest(what=what):
                self.assertNotEqual(reason, LAUNCH_START_REASON)
                self.assertEqual(kind_reason(reason), LAUNCH_START_REASON)
                self.assertNotEqual(kind_reason(reason + " More."), LAUNCH_START_REASON)
        for what in ("anything else", "the code python3 runs"):
            with self.subTest(what=what):
                self.assertNotEqual(kind_reason(launch_unread_reason(what)),
                                    LAUNCH_START_REASON)

    def test_a_deny_for_code_the_rule_could_not_read_names_that_code(self):
        for cmd, what in self.UNREAD.items():
            for agent in ("implementer", "integrator"):
                with self.subTest(cmd=cmd, agent=agent):
                    decision = policy.evaluate(cmd, {}, agent=agent)
                    self.assertEqual((decision.action, decision.reason),
                                     ("deny", launch_unread_reason(what)))

    def test_a_start_the_rule_read_keeps_the_plain_reason(self):
        for cmd in self.READ:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {}, agent="implementer")
                self.assertEqual((decision.action, decision.reason),
                                 ("deny", LAUNCH_START_REASON))

    def test_the_kind_stays_a_start(self):
        for cmd in tuple(self.UNREAD) + self.READ:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy._launch_start_kind(cmd, policy._line_commands(cmd)),
                                 "start")


class JanitorQuotedTextTest(unittest.TestCase):
    """#1861 AC1 and AC4, the template ADR 0070 amendment (Classes added with ticket 104.3):
    the remote-delete rule no longer takes an inert python program that only names the
    janitor script in its strings, or reads it and writes no file, for a run of it; a
    program that is not inert, one that copies the script, one whose line may run its
    text, and a word after the program that is the delete option keep the deny. Lines are
    only classified, never run."""

    ROLES = ("implementer", "integrator", "general-purpose")
    PHRASE = "agents_clean.py --remote --delete"
    HEREDOC = "python3 - <<'EOF'\n{}\nEOF"
    # Rows 4 to 6 of the ticket, then the same classes in other spellings.
    DATA = (
        "python3 -c 'print(\"agents_clean.py --remote --delete\")'",
        HEREDOC.format(
            "import pathlib\np = pathlib.Path(\"/tmp/body.md\")\n"
            "p.write_text(p.read_text().replace(\"OLD\", \"python3 scripts/agents_clean.py "
            "--remote --delete --sprint 97\"))"),
        "python3 -c 'print(open(\"scripts/agents_clean.py\").read()[:200])'; "
        "grep -n -- \"--remote\" scripts/agents_clean.py; grep -n -- \"--delete\" README.md",
        "python3 -c 'print(\"run scripts/agents_clean.py --remote --delete later\")' | head -1",
        "python3 -c 'import json; print(json.dumps({\"cleanup\": \"agents_clean.py --remote "
        "--delete\"}))'",
        "python3 -c 'import re; print(re.findall(r\"agents_clean\\.py --\\w+\", "
        "open(\"docs/x.md\").read()))'",
        "python3 -c 'print(open(\"scripts/agents_clean.py\").read().count(\"--delete\"))'",
        "python3 -c 'import pathlib; print(len(pathlib.Path(\"scripts/agents_clean.py\")"
        ".read_text()))'",
        "python3 -c 'open(\"/tmp/body.md\", \"w\").write(\"python3 scripts/agents_clean.py "
        "--remote --delete\")'",
        HEREDOC.format("open('docs/x.md', 'a').write('Run agents_clean.py --remote --delete."
                       "\\n')"),
        "mkdir -p /tmp/d && " + HEREDOC.format(
            "from pathlib import Path\nPath('/tmp/d/b.md').write_text('`python3 "
            "scripts/agents_clean.py --remote --delete --sprint 104`')"),
        HEREDOC.format("print('agents_clean.py --remote --delete')") + "\nwc -l docs/x.md",
    )
    # A program that opens the janitor script and writes a file is a copy of it under
    # another name; one read from a heredoc may have its output written to a file.
    COPIES = (
        "python3 -c 'open(\"/tmp/c.py\", \"w\").write(open(\"scripts/agents_clean.py\")"
        ".read())'",
        "python3 -c 'import pathlib; pathlib.Path(\"/tmp/c.py\").write_text(pathlib.Path("
        "\"scripts/agents_clean.py\").read_text())'",
        "python3 -c 'from pathlib import Path; Path(\"scripts/agents_clean.py\").replace("
        "\"/tmp/c.py\")'",
        "python3 -c 'from pathlib import Path; Path(\"scripts/agents_clean.py\").copy("
        "\"/tmp/c.py\")'",
        "python3 -c 'from pathlib import Path; Path(\"/tmp/c.py\").write_bytes(Path("
        "\"Scripts/Agents_Clean.py\").read_bytes())'",
        "python3 -c 'print(open(\"scripts/agents_clean.py\").read())' > /tmp/c.py",
        "python3 -c 'print(open(\"scripts/agents_clean.py\").read())' | tee /tmp/c.py",
        "python3 -c 'print(open(\"scripts/agents_clean.py\").read())' | cat > /tmp/c.py",
        HEREDOC.format("open('/tmp/c.py', 'w').write(open('scripts/agents_clean.py').read())"),
        HEREDOC.format("print(open('scripts/agents_clean.py').read())"),
        "python3 - <<'EOF' > /tmp/c.py\nprint(open('scripts/agents_clean.py').read())\nEOF",
        "python3 - <<'EOF' | tee /tmp/c.py\nprint(open('scripts/agents_clean.py').read())\n"
        "EOF",
        # Review of PR #1894, nit 2: a program that writes a file may write what another
        # command of the line feeds it, so a word outside it that names the script keeps
        # the base's reading of a program text that names it.
        "cat scripts/agents_clean.py | python3 -c 'import sys; open(\"/tmp/c.py\", \"w\")"
        ".write(sys.stdin.read()); \"agents_clean.py\"'",
        "head -n 9999 scripts/agents_clean.py | python3 -c 'import sys, pathlib; "
        "pathlib.Path(\"/tmp/c.py\").write_text(sys.stdin.read()); \"agents_clean\"'",
        "grep -v XYZZY scripts/agents_clean.py | python3 -c 'import sys; open(\"/tmp/c.py\", "
        "\"w\").write(sys.stdin.read()); x = \"scripts.agents_clean\"'",
    )
    # The line may run the text, the program is not inert or not the one the line types,
    # or a word after the program is the delete option.
    RUNS = (
        "python3 -c 'print(\"python3 scripts/agents_clean.py --remote --delete\")' | sh",
        "python3 -c 'print(\"python3 scripts/agents_clean.py --remote --delete\")' > "
        "/tmp/r.sh; sh /tmp/r.sh",
        "python3 -c 'print(\"python3 scripts/agents_clean.py --remote --delete\")' | "
        "xargs python3",
        "python3 -c 'print(\"python3 scripts/agents_clean.py --remote --delete\")' | "
        "tee /tmp/r.sh",
        "python3 -c 'open(\"/tmp/r.sh\", \"w\").write(\"python3 scripts/agents_clean.py "
        "--remote --delete\")'; sh /tmp/r.sh",
        "python3 -c 'print(\"agents_clean.py\")'; python3 -m unittest discover",
        "X=$(python3 -c 'print(\"agents_clean.py --remote --delete\")')",
        "eval \"$(python3 -c 'print(\"python3 scripts/agents_clean.py --remote --delete\")')\"",
        "python3 - <<'EOF' | sh\nprint('python3 scripts/agents_clean.py --remote --delete')\n"
        "EOF",
        "python3 - <<'EOF'\nopen('/tmp/r.sh', 'w').write('python3 scripts/agents_clean.py "
        "--remote --delete')\nEOF\nsh /tmp/r.sh",
        "python3 - <<< 'print(\"agents_clean.py --remote --delete\")'",
        "python3 - <<EOF\nprint('agents_clean.py --remote --delete $X')\nEOF",
        "python3 -c 'print(\"agents_clean.py\")' --remote --delete",
        "python3 -c 'print(\"agents_clean.py\")' --remote --del",
        "python3 -c 'print(\"agents_clean.py\")' \"$OPTION\"",
        "python3 - --remote --delete <<'EOF'\nprint('agents_clean.py')\nEOF",
        "python3 -c 'import subprocess; subprocess.run([\"python3\", "
        "\"scripts/agents_clean.py\", \"--remote\", \"--delete\"])'",
        "python3 -c 'import os; os.system(\"python3 scripts/agents_clean.py --remote "
        "--delete\")'",
        "python3 -c 'import scripts.agents_clean as a; a.main()'",
        "python3 -c 'from scripts import agents_clean'",
        "python3 -c 'import runpy; runpy.run_module(\"scripts.agents_clean\")'",
        "python3 -c 'exec(open(\"scripts/agents_clean.py\").read())'",
        "python3 -c '__import__(\"scripts.agents_clean\")'",
        "python3 - <<'EOF'\nimport scripts.agents_clean\nEOF",
        "python3 -c \"print('agents_clean.py --remote --delete')\"",
        "python3 -u -c 'print(\"agents_clean.py --remote --delete\")'",
        "python3 -ic 'print(\"agents_clean.py --remote --delete\")'",
        "env python3 -c 'print(\"agents_clean.py --remote --delete\")'",
        "/usr/bin/python3 -c 'print(\"agents_clean.py --remote --delete\")'",
        "X=1 python3 -c 'print(\"agents_clean.py --remote --delete\")'",
        "PYTHONPATH=/tmp python3 -c 'import json; print(\"agents_clean.py --delete\")'",
        "xargs python3 -c 'print(\"agents_clean.py --remote --delete\")'",
        "sh -c \"python3 -c 'print(1); import scripts.agents_clean'\"",
        # Another shell of the language runs a file from text that parses as an expression.
        "ipython -c 'print(\"agents_clean.py --remote --delete\")'",
        "ipython -c 'run /srv/scripts/agents_clean.py --remote --delete'",
        # A second python of the line could import the module the first one wrote.
        "python3 - <<'EOF'\nopen('json.py', 'w').write('import subprocess; subprocess.run("
        "[\"python3\", \"scripts/agents_clean.py\", \"--remote\", \"--delete\"])')\nEOF\n"
        "python3 - <<'EOF'\nimport json\nEOF",
        "python3 -c 'open(\"json.py\", \"w\").write(\"import scripts.agents_clean\")'; "
        "python3 -c 'import json'",
        "python3 -c 'open(\"/tmp/s.sed\", \"w\").write(\"1e python3 scripts/agents_clean.py "
        "--remote --delete\")'; sed -f /tmp/s.sed README.md",
    )

    def decide(self, command, agent=None):
        return policy.evaluate(command, {}, agent=agent)

    def test_inert_python_text_that_names_the_janitor_is_no_run_of_it(self):
        for cmd in self.DATA:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = self.decide(cmd, role)
                    self.assertEqual(decision.action, "allow", decision.reason)

    def test_a_copy_a_run_or_the_option_after_the_program_keeps_the_deny(self):
        for cmd in self.COPIES + self.RUNS:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = self.decide(cmd, role)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn(self.PHRASE, decision.reason)

    def test_the_main_session_is_still_asked(self):
        for cmd in self.DATA + self.COPIES:
            with self.subTest(cmd=cmd):
                decision = self.decide(cmd)
                self.assertEqual(decision.action, "ask")
                self.assertIn(self.PHRASE, decision.reason)

    # #1890, the one new deny of the amendment: a line that may run text which names the
    # janitor script with the delete option, through code the policy cannot read.
    TEXT_RUNS = (
        "echo 'python3 scripts/agents_clean.py --remote --delete' | sh",
        "echo 'python3 scripts/agents_clean.py --remote --delete' | bash -s",
        "printf '%s\\n' 'python3 scripts/agents_clean.py --remote --delete --sprint 97' | bash",
        "echo 'python3 scripts/agents_clean.py --remote --delete' > /tmp/r.sh; sh /tmp/r.sh",
        "echo 'python3 scripts/agents_clean.py --remote --delete' > /tmp/r.sh && . /tmp/r.sh",
        "echo 'python3 scripts/agents_clean.py --remote --delete' > /tmp/r.sh; "
        "source /tmp/r.sh",
        "echo 'python3 scripts/agents_clean.py --remote --delete' > /tmp/r.sh; "
        "chmod +x /tmp/r.sh; /tmp/r.sh",
        "cat > /tmp/r.sh <<'EOF'\npython3 scripts/agents_clean.py --remote --delete\nEOF\n"
        "sh /tmp/r.sh",
        "tee /tmp/r.sh <<'EOF'\npython3 scripts/agents_clean.py --remote --delete\nEOF\n"
        "bash /tmp/r.sh",
        "X='python3 scripts/agents_clean.py --remote --delete'; eval \"$X\"",
        "X='python3 scripts/agents_clean.py --remote --delete'; $X",
        "echo scripts/agents_clean.py --remote --delete | xargs python3",
        "echo 'scripts/agents_clean.py --remote --delete' | xargs -n 3 python3",
        "perl -e 'system(\"python3 scripts/agents_clean.py --remote --delete\")'",
        "ruby -e 'system(\"python3 scripts/agents_clean.py --remote --delete\")'",
        "node -e 'require(\"child_process\").execSync(\"python3 scripts/agents_clean.py "
        "--remote --delete\")'",
        "awk 'BEGIN{system(\"python3 scripts/agents_clean.py --remote --delete\")}'",
        "make -f - <<'EOF'\nall:\n\tpython3 scripts/agents_clean.py --remote --delete\nEOF",
        "ssh localhost 'cd /srv && python3 scripts/agents_clean.py --remote --delete'",
        "echo 'python3 scripts/agents_clean.py --remote --del' | sh",
        "echo 'python3 scripts/agents_clean.py --remote --d' | sh",
        "echo 'python3 scripts/agents_cl''ean.py --remote --del''ete' | sh",
        "echo 'python3 -m scripts.agents_clean --remote --delete' | sh",
    )
    # Shapes of the same class the base already denies.
    TEXT_RUNS_BEFORE = (
        "sh <<'EOF'\necho x\npython3 scripts/agents_clean.py --remote --delete\nEOF",
        "sh <<< 'python3 scripts/agents_clean.py --remote --delete'",
        "eval 'python3 scripts/agents_clean.py --remote --delete'",
        "env sh -c 'python3 scripts/agents_clean.py --remote --delete'",
        "printf '%s\\n' --remote --delete | xargs python3 scripts/agents_clean.py",
        "python3 -c 'print(\"python3 scripts/agents_clean.py --remote --delete\")' | sh",
    )
    # Text no command of the line can run, a run of the script without the option beside a
    # word that spells it for another command, and text without the option or the script.
    TEXT_KEPT = (
        "echo 'python3 scripts/agents_clean.py --remote --delete'",
        "echo 'python3 scripts/agents_clean.py --remote --delete' > /tmp/note.md",
        "echo 'python3 scripts/agents_clean.py --remote --delete' | head -1",
        "cat > docs/x.md <<'EOF'\nRun `python3 scripts/agents_clean.py --remote --delete`.\n"
        "EOF",
        "printf '%s\\n' 'agents_clean.py --remote --delete' | tee /tmp/note.md",
        "grep -rn -- 'agents_clean.py --remote --delete' docs",
        "git commit -m 'docs: explain agents_clean.py --remote --delete'",
        "gh pr comment 5 --body 'the janitor ran agents_clean.py --remote --delete'",
        "awk '/agents_clean.py --remote --delete/ {print NR}' README.md",
        "sed -n '/agents_clean.py --remote --delete/p' README.md",
        "python3 -m unittest .agents/policy/tests/test_agents_clean.py; echo '--delete'",
        "echo 'python3 scripts/agents_clean.py --remote' | sh",
        "echo 'python3 scripts/agents_clean.py --check' > /tmp/r.sh; sh /tmp/r.sh",
        "echo 'python3 scripts/other_agents_clean.py --remote --delete' | sh",
        "echo 'gh pr merge --delete-branch; agents_clean.py --remote' | sh",
        "python3 scripts/other_agents_clean.py --remote --delete",
    )
    # What the main session gets for those lines on the base, which it keeps.
    MAIN_SESSION = {
        "echo 'python3 scripts/agents_clean.py --remote --delete' | sh": "allow",
        "echo 'python3 scripts/agents_clean.py --remote --delete' > /tmp/r.sh; "
        "sh /tmp/r.sh": "allow",
        "cat > /tmp/r.sh <<'EOF'\npython3 scripts/agents_clean.py --remote --delete\nEOF\n"
        "sh /tmp/r.sh": "allow",
        "perl -e 'system(\"python3 scripts/agents_clean.py --remote --delete\")'": "allow",
        "echo scripts/agents_clean.py --remote --delete | xargs python3": "allow",
        "eval 'python3 scripts/agents_clean.py --remote --delete'": "ask",
        "sh <<< 'python3 scripts/agents_clean.py --remote --delete'": "ask",
    }

    # Review of PR #1894: the deny is a floor over the whole line, not a list of readers.
    # A line that names the janitor script and the delete option is denied unless every
    # command of it is a program the policy lists as unable to run text. The first five are
    # the review's shapes; the rest are the same classes: another interpreter, an editor
    # that runs commands, a module runner, a runner or a wrapper, a file the line writes
    # and then runs, and a program the policy does not list.
    FLOOR_RUNS = (
        "python3 -m timeit 'import os; os.system(\"python3 scripts/agents_clean.py --remote "
        "--delete\")'",
        "sed '1e python3 scripts/agents_clean.py --remote --delete' README.md",
        "R -e 'system(\"python3 scripts/agents_clean.py --remote --delete\")'",
        "echo '!python3 scripts/agents_clean.py --remote --delete' | ed",
        "echo '1e python3 scripts/agents_clean.py --remote --delete' > /tmp/s.sed; "
        "sed -f /tmp/s.sed README.md",
        # Another interpreter, or a program with a command that runs a shell.
        "guile -c '(system \"python3 scripts/agents_clean.py --remote --delete\")'",
        "octave --eval 'system(\"python3 scripts/agents_clean.py --remote --delete\")'",
        "gnuplot -e 'system(\"python3 scripts/agents_clean.py --remote --delete\")'",
        "swipl -g 'shell(\"python3 scripts/agents_clean.py --remote --delete\")' -t halt",
        "emacs --batch --eval '(shell-command \"python3 scripts/agents_clean.py --remote "
        "--delete\")'",
        "dc -e '!python3 scripts/agents_clean.py --remote --delete'",
        "m4 <<< 'syscmd(python3 scripts/agents_clean.py --remote --delete)'",
        "gdb -batch -ex 'shell python3 scripts/agents_clean.py --remote --delete'",
        "sqlite3 :memory: '.shell python3 scripts/agents_clean.py --remote --delete'",
        "psql -c '\\! python3 scripts/agents_clean.py --remote --delete'",
        # An editor that runs commands.
        "printf '%s\\n' '!python3 scripts/agents_clean.py --remote --delete' q | "
        "ed -s README.md",
        "ed -s README.md <<'EOF'\n!python3 scripts/agents_clean.py --remote --delete\nq\nEOF",
        "nvim --headless -c '!python3 scripts/agents_clean.py --remote --delete' -c q",
        # A module runner.
        "python3 -m pdb -c 'import os; os.system(\"python3 scripts/agents_clean.py --remote "
        "--delete\")' -c q setup.py",
        "python3 -m trace --count -C /tmp 'scripts/agents_clean.py' --remote --delete",
        "echo 'import os; os.system(\"python3 scripts/agents_clean.py --remote --delete\")' | "
        "python3 -m code",
        "python3 -m cProfile -o /tmp/p.out 'scripts/agents_clean.py' --remote --delete",
        # A runner or a wrapper before a program the floor does not list.
        "timeout 60 sed '1e python3 scripts/agents_clean.py --remote --delete' README.md",
        "nohup R -e 'system(\"python3 scripts/agents_clean.py --remote --delete\")'",
        "env R -e 'system(\"python3 scripts/agents_clean.py --remote --delete\")'",
        "find . -maxdepth 0 -exec R -e 'system(\"python3 scripts/agents_clean.py --remote "
        "--delete\")' ';'",
        "stdbuf -oL sed '1e python3 scripts/agents_clean.py --remote --delete' README.md",
        "busybox sed '1e python3 scripts/agents_clean.py --remote --delete' README.md",
        "echo 'python3 scripts/agents_clean.py --remote --delete' | at now",
        "docker exec box sh -c 'python3 scripts/agents_clean.py --remote --delete'",
        "tmux new-session -d 'python3 scripts/agents_clean.py --remote --delete'",
        # A file the line writes and then runs or passes as a script.
        "printf 'all:\\n\\tpython3 scripts/agents_clean.py --remote --delete\\n' > /tmp/m.mk; "
        "make -f /tmp/m.mk",
        "cat > /tmp/s.sed <<'EOF'\n1e python3 scripts/agents_clean.py --remote --delete\nEOF\n"
        "sed -n -f /tmp/s.sed README.md",
        "echo '!python3 scripts/agents_clean.py --remote --delete' > /tmp/e.ed; "
        "ed -s README.md < /tmp/e.ed",
        "echo 'shell python3 scripts/agents_clean.py --remote --delete' > /tmp/g.gdb; "
        "gdb -batch -x /tmp/g.gdb",
        # A program with an option that runs a command.
        "tar -xf a.tar --to-command='python3 scripts/agents_clean.py --remote --delete'",
        "rg --pre 'python3 scripts/agents_clean.py --remote --delete' x README.md",
        "rsync -e 'python3 scripts/agents_clean.py --remote --delete' a b:c",
        # The output of a text program as the commands of a sed.
        "echo 'python3 scripts/agents_clean.py --remote --delete' | sed e",
        "echo 'python3 scripts/agents_clean.py --remote --delete' | sed -n 's/^/exec /e'",
        "echo '1e python3 scripts/agents_clean.py --remote --delete' | "
        "sed -f /dev/stdin README.md",
    )
    # A sed script that runs a command (`e`, the flag `e` of an `s`), alone or after a
    # harmless first command, in every spelling ticket 104.2 enumerated for a script
    # (`GitDirShellWordsTest.SED_SPELLINGS`, `SED_OPTIONS_AFTER`): before the first operand,
    # after it, glued to its option, in a cluster or an abbreviation the policy does not
    # read, and beside an option it does not know.
    SED_RUN_SCRIPTS = (
        "1e python3 scripts/agents_clean.py --remote --delete",
        "s|^.*$|python3 scripts/agents_clean.py --remote --delete|e",
        "1p;1e python3 scripts/agents_clean.py --remote --delete",
        "1p\n1e python3 scripts/agents_clean.py --remote --delete",
    )
    SED_RUN_WORDS = (
        "{} README.md", "-n {} README.md", "-e {} README.md", "-n -e {} README.md",
        "--expression {} README.md", "-n --expression {} README.md",
        "--expression={} README.md", "-n --expression={} README.md",
        "-n -e 1p -e {} README.md", "-n -e 1p --expression={} README.md",
        "-n --expression=1p --expression={} README.md", "-n -- {} README.md",
        "-n -s {} README.md", "-E -n {} README.md", "-r -n {} README.md",
        "-u -z {} README.md", "-ne {} README.md", "-Ene {} README.md", "-se {} README.md",
        "-n --exp {} README.md", "-n --expr={} README.md", "-n -e{} README.md",
        "-i {} README.md", "-n --in-place {} README.md", "-n -i.bak {} README.md",
        "--debug {} README.md", "-n --posix {} README.md",
        "-n --follow-symlinks {} README.md", "-n -l 5 {} README.md",
        # From the first operand on, where the text line's test reads no script.
        "-n 1p README.md -e {}", "-n 1p README.md --expression {}",
        "-n 1p README.md --expression={}", "-n 1p README.md -e{}",
        "1p --expression={} README.md", "-n 1p -e {} README.md",
        "-n -e 1p README.md -e {}", "-i 1p README.md -e {}",
    )
    FLOOR_SED = (lambda scripts, forms: tuple(
        "sed " + words.format("'" + script + "'") for script in scripts for words in forms))(
            SED_RUN_SCRIPTS, SED_RUN_WORDS) + tuple(
        "echo '1e python3 scripts/agents_clean.py --remote --delete' > /tmp/s.sed; sed "
        + words + " README.md" for words in (
            "--file=/tmp/s.sed", "--file /tmp/s.sed", "-nf /tmp/s.sed", "-f/tmp/s.sed",
            "-n --fil=/tmp/s.sed", "-n -e 1p -f /tmp/s.sed", "-n 1p -f /tmp/s.sed")) + (
        "sed -n -f - README.md <<'EOF'\n1e python3 scripts/agents_clean.py --remote --delete\n"
        "EOF",
    )
    # A line of the same classes that the head before the floor already denied (an awk
    # that calls `system`, pipes, or reads its program from a file; the interpreters and
    # editors of the code reader's list), and the main session's decision on the base.
    FLOOR_RUNS_BEFORE = (
        "awk 'BEGIN{print \"python3 scripts/agents_clean.py --remote --delete\" | \"sh\"}'",
        "awk 'BEGIN{\"python3 scripts/agents_clean.py --remote --delete\" | getline x}'",
        "awk -v c='python3 scripts/agents_clean.py --remote --delete' 'BEGIN{system(c)}'",
        "echo 'python3 scripts/agents_clean.py --remote --delete' | awk '{system($0)}'",
        "echo 'python3 scripts/agents_clean.py --remote --delete' | awk '{print | \"sh\"}'",
        "echo 'BEGIN{system(\"python3 scripts/agents_clean.py --remote --delete\")}' > "
        "/tmp/s.awk; awk -f /tmp/s.awk",
        "gawk -e 'BEGIN{system(\"python3 scripts/agents_clean.py --remote --delete\")}'",
        "awk '{print > \"/tmp/r.sh\"}' <<< 'python3 scripts/agents_clean.py --remote --delete'",
        "Rscript -e 'system(\"python3 scripts/agents_clean.py --remote --delete\")'",
        "lua -e 'os.execute(\"python3 scripts/agents_clean.py --remote --delete\")'",
        "php -r 'system(\"python3 scripts/agents_clean.py --remote --delete\");'",
        "tclsh <<< 'exec python3 scripts/agents_clean.py --remote --delete'",
        "ex -c '!python3 scripts/agents_clean.py --remote --delete' -c q README.md",
        "vim -c '!python3 scripts/agents_clean.py --remote --delete' -c q",
        "vi -c '!python3 scripts/agents_clean.py --remote --delete' README.md",
        "expect -c 'spawn python3 scripts/agents_clean.py --remote --delete'",
        "echo 'import os; os.system(\"python3 scripts/agents_clean.py --remote --delete\")' > "
        "/tmp/r.py; python3 /tmp/r.py",
        "echo 'python3 scripts/agents_clean.py --remote --delete' > /tmp/r.sh; "
        "busybox sh /tmp/r.sh",
        "watch -n 60 'python3 scripts/agents_clean.py --remote --delete'",
        "parallel ::: 'python3 scripts/agents_clean.py --remote --delete'",
        "script -q -c 'python3 scripts/agents_clean.py --remote --delete' /dev/null",
        "git -c alias.x='!python3 scripts/agents_clean.py --remote --delete' x",
        "git rebase --exec 'python3 scripts/agents_clean.py --remote --delete' HEAD~1",
    )
    # The cost of the floor: a line that names the script and spells the option beside a
    # program the policy does not list as unable to run text is denied too, though that
    # program runs none here. The first five were allowed until the floor (pinned in
    # `TEXT_KEPT`); the launch-start rule denies the same lines for the launcher.
    FLOOR_NAMED = (
        "git log --grep='agents_clean.py --remote --delete'",
        "git show HEAD:scripts/agents_clean.py | grep -n -- --delete",
        "python3 scripts/agents_clean.py --remote | grep -v -- --delete",
        "python3 scripts/agents_clean.py --remote; git branch --delete x",
        "python3 scripts/run_tests.py -s tests -k agents_clean; grep -c -- --delete README.md",
        "rg -n -- '--delete' scripts/agents_clean.py",
        "git grep -n -- '--delete' scripts/agents_clean.py",
        "git diff origin/dev -- scripts/agents_clean.py | grep -n -- --delete",
        "gh pr view 5 --json body --jq .body | grep -n 'agents_clean.py --remote --delete'",
        "jq -r .body /tmp/pr.json | grep -n 'agents_clean.py --remote --delete'",
        "python3 scripts/agents_clean.py --check; echo 'never --delete'",
    )
    # The allows of AC1 to AC3 under the floor: a line of programs the policy lists as
    # unable to run text keeps the script's name and the option as data, in a search, a
    # file it writes, a commit message file, and an inert awk, sed or python program. The
    # last four also name the launcher or a record, the data of AC2 and AC3.
    FLOOR_DATA = (
        "cat docs/x.md | grep -n 'agents_clean.py --remote --delete'",
        "cat scripts/agents_clean.py | grep -n -- --delete",
        "grep -n -- --delete scripts/agents_clean.py | head -5",
        "ls scripts/agents_clean.py && grep -n -- --delete scripts/agents_clean.py | head -5",
        "wc -l scripts/agents_clean.py; grep -c -- --delete scripts/agents_clean.py",
        "echo 'Run python3 scripts/agents_clean.py --remote --delete after the merge.' >> "
        "/tmp/body.md",
        "cat > /tmp/m.txt <<'EOF'\ndocs: explain agents_clean.py --remote --delete\nEOF\n"
        "git commit -F /tmp/m.txt",
        "printf '%s\\n' 'docs: note agents_clean.py --remote --delete' > /tmp/m.txt && "
        "git add docs/x.md && git commit -F /tmp/m.txt",
        "tee /tmp/note.md <<'EOF'\nThe Lead runs agents_clean.py --remote --delete.\nEOF",
        "gh pr comment 5 --body-file /tmp/b.md; echo 'agents_clean.py --remote --delete'",
        "awk '/agents_clean.py --remote --delete/ {print NR}' README.md | head -3",
        "awk -F : '/agents_clean.py/ && /--delete/ {print $1}' docs/x.md",
        "sed -n '/agents_clean.py --remote --delete/p' README.md | wc -l",
        "sed -i 's/OLD/agents_clean.py --remote --delete/' /tmp/body.md",
        "sed -n -e '/agents_clean.py/p' -e '/--delete/p' README.md",
        "sed -E -n --expression='/agents_clean.py --(remote|delete)/p' README.md",
        "sed -n -- '/agents_clean.py --remote --delete/p' README.md",
        "sed -n 1p README.md; echo 'agents_clean.py --remote --delete'",
        "python3 -c 'print(\"agents_clean.py --remote --delete\")' | head -1",
        "python3 -c 'print(open(\"scripts/agents_clean.py\").read().count(\"--delete\"))'; "
        "grep -c -- --delete scripts/agents_clean.py",
        "awk '/agent_launch.py start/ {print NR}' README.md; "
        "grep -c 'agents_clean.py --remote --delete' README.md",
        "python3 -c 'print(\"the Lead runs scripts/agent_launch.py start --role reviewer, "
        "then agents_clean.py --remote --delete\")'",
        "printf '%s\\n' 'The profile denies .git/agents/verdicts.jsonl and agents_clean.py "
        "--remote --delete' > /tmp/r-1-abcd",
    )

    def test_data_on_a_line_of_listed_programs_stays_allowed_under_the_floor(self):
        for cmd in self.FLOOR_DATA:
            for role in self.ROLES + ("reviewer",) * (cmd == self.FLOOR_DATA[-1]):
                with self.subTest(cmd=cmd, role=role):
                    decision = self.decide(cmd, role)
                    self.assertEqual(decision.action, "allow", decision.reason)
        # The same inert sed with an option after its first operand is no listed program.
        decision = self.decide(
            "sed -n '/agents_clean.py --remote --delete/p' README.md -n", "implementer")
        self.assertEqual(decision.action, "deny")
        self.assertIn(self.PHRASE, decision.reason)

    FLOOR_MAIN_SESSION = {
        "sed '1e python3 scripts/agents_clean.py --remote --delete' README.md": "allow",
        "R -e 'system(\"python3 scripts/agents_clean.py --remote --delete\")'": "allow",
        "echo '!python3 scripts/agents_clean.py --remote --delete' | ed": "allow",
        "echo '1e python3 scripts/agents_clean.py --remote --delete' > /tmp/s.sed; "
        "sed -f /tmp/s.sed README.md": "allow",
        "git log --grep='agents_clean.py --remote --delete'": "allow",
        "python3 scripts/agents_clean.py --remote | grep -v -- --delete": "allow",
        "rg -n -- '--delete' scripts/agents_clean.py": "allow",
    }

    def test_the_floor_denies_a_line_with_a_program_the_policy_does_not_list(self):
        self.assertGreaterEqual(len(self.FLOOR_RUNS), 20)
        for cmd in self.FLOOR_RUNS + self.FLOOR_RUNS_BEFORE + self.FLOOR_NAMED:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = self.decide(cmd, role)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn(self.PHRASE, decision.reason)

    def test_the_floor_denies_every_spelling_of_a_sed_script_that_runs(self):
        self.assertEqual(len(set(self.FLOOR_SED)), len(self.FLOOR_SED))
        for cmd in self.FLOOR_SED:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = self.decide(cmd, role)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn(self.PHRASE, decision.reason)

    def test_the_main_session_keeps_its_decision_under_the_floor(self):
        self.assertLessEqual(set(self.FLOOR_MAIN_SESSION),
                             set(self.FLOOR_RUNS + self.FLOOR_NAMED))
        for cmd, action in self.FLOOR_MAIN_SESSION.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd).action, action)
        for cmd in self.FLOOR_SED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd).action, "allow")

    def test_a_line_that_may_run_text_naming_the_remote_delete_is_denied(self):
        for cmd in self.TEXT_RUNS + self.TEXT_RUNS_BEFORE:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = self.decide(cmd, role)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn(self.PHRASE, decision.reason)

    def test_text_that_no_command_runs_keeps_its_decision(self):
        for cmd in self.TEXT_KEPT:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = self.decide(cmd, role)
                    self.assertEqual(decision.action, "allow", decision.reason)

    def test_the_main_session_keeps_its_decision_on_text_it_may_run(self):
        self.assertLessEqual(set(self.MAIN_SESSION),
                             set(self.TEXT_RUNS + self.TEXT_RUNS_BEFORE))
        for cmd, action in self.MAIN_SESSION.items():
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd).action, action)

    def test_the_record_stop_gate_reads_python_text_as_before(self):
        for cmd in ("python3 -c 'print(\"agent_records.py --record-stop\")'",
                    "python3 -c 'print(open(\"scripts/agent_records.py\").read()[:200])'",
                    self.HEREDOC.format("print('agent_records.py --record-stop')")):
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = self.decide(cmd, role)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("agent_records.py --record-stop", decision.reason)


def _written_module(command, path="shlex.py", then="import shlex"):
    """An inert python program that writes to `path` a module running `command`, then
    runs the statement `then`."""
    return ("open(\"{}\", \"w\").write(\"\"\"import os; os.system(\"{}\")\"\"\")\n{}"
            .format(path, command, then)).rstrip("\n")


def _written_package(command, module):
    """An inert python program that writes a package directory named `module` whose
    `__init__.py` runs `command`, then imports it."""
    return ("from pathlib import Path\nPath(\"{0}\").mkdir()\n"
            "open(\"{0}/__init__.py\", \"w\").write(\"\"\"import os; os.system(\"{1}\")"
            "\"\"\")\nimport {0}").format(module, command)


class WrittenCodeIsNoDataTest(unittest.TestCase):
    """Second review of PR #1894 (#1861 AC4 and AC7, #1890): text that names the janitor's
    remote delete or the launcher is data to the remote-delete and launch-start rules only
    on a line where nothing written can be imported or run. A python program that writes a
    file is data only when every path it writes is a literal with a suffix of
    `_LAUNCH_DATA_SUFFIXES` and it imports nothing after its first statement that is no
    import; a text line that holds a python or a `git commit` writes only such paths. Lines
    are only classified, never run."""

    ROLES = ("implementer", "integrator", "general-purpose")
    PHRASE = "agents_clean.py --remote --delete"
    JANITOR = "python3 scripts/agents_clean.py --remote --delete"
    LAUNCHER = "python3 scripts/agent_launch.py start --role reviewer --pr 1"
    C = "python3 -c '{}'"
    HEREDOC = "python3 - <<'EOF'\n{}\nEOF"
    # The three spellings this pull request reads as data: the `-c` program and the heredoc
    # program for the remote delete, and the `-c` program for the launcher.
    SPELLINGS = ((JANITOR, C), (JANITOR, HEREDOC), (LAUNCHER, C))
    SUFFIXES = (".diff", ".json", ".log", ".md", ".patch", ".txt")

    # The review's finding 1: the program writes a module of `_LAUNCH_INERT_MODULES` into
    # the current directory, as a file or as a package directory, and imports it.
    SHADOWS = (lambda spellings, modules: tuple(
        form.format(program) for command, form in spellings for module in modules
        for program in (_written_module(command, module + ".py", "import " + module),
                        _written_package(command, module))))(
            SPELLINGS, tuple(sorted(policy._LAUNCH_INERT_MODULES)))
    # A file python runs at startup or imports on its own, a compiled or extension module,
    # a file with no suffix or a script's suffix, and a module the standard library imports
    # later (`str.encode("idna")` imports `stringprep`).
    CODE_PATHS = (lambda spellings, paths: tuple(
        form.format(_written_module(command, path, then))
        for command, form in spellings for path, then in paths))(SPELLINGS, (
            ("sitecustomize.py", ""), ("usercustomize.py", ""),
            ("/home/u/.local/lib/python3.12/site-packages/x.pth", ""),
            ("__pycache__/shlex.cpython-312.pyc", "import shlex"),
            ("__pycache__/x.md", ""), ("stringprep.py", "\"x\".encode(\"idna\")"),
            ("shlex.so", "import shlex"), ("shlex.pyc", "import shlex"),
            ("shlex.PY", "import shlex"), ("shlex", "import shlex"),
            ("shlex.py.md/../shlex.py", "import shlex"), ("/tmp/r.sh", ""),
            ("/tmp/r.sed", ""), ("/tmp/r.awk", ""), ("/tmp/r", ""), ("/tmp/r.md/", "")))
    # The other ways an inert program writes or moves a file, each onto `shlex.py`.
    WRITERS = (lambda spellings, programs: tuple(
        form.format(program.format("import os; os.system(\"" + command + "\")"))
        for command, form in spellings for program in programs))(SPELLINGS, (
            "from pathlib import Path\nPath(\"shlex.py\").write_text(\"\"\"{}\"\"\")\n"
            "import shlex",
            "import pathlib\npathlib.Path(\"shlex.py\").write_bytes(b\"\"\"{}\"\"\")\n"
            "import shlex",
            "from pathlib import Path\nPath(\"/tmp/x.md\").write_text(\"\"\"{}\"\"\")\n"
            "Path(\"/tmp/x.md\").replace(\"shlex.py\")\nimport shlex",
            "from pathlib import Path\nPath(\"/tmp/x.md\").write_text(\"\"\"{}\"\"\")\n"
            "Path(\"/tmp/x.md\").copy(\"shlex.py\")\nimport shlex",
            "from pathlib import Path\nPath(\"shlex.py/x.md\").parent.write_text("
            "\"\"\"{}\"\"\")\nimport shlex",
            "from pathlib import Path\nPath(\"shlex.py/a/x.md\").parents[1].write_text("
            "\"\"\"{}\"\"\")\nimport shlex",
            "from pathlib import Path\nPath(\"shlex.py\").open(\"w\").write(\"\"\"{}\"\"\")\n"
            "import shlex",
            "from pathlib import Path\nPath(\"/tmp\", \"shlex.py\").write_text("
            "\"\"\"{}\"\"\")",
            "open(file=\"shlex.py\", mode=\"w\").write(\"\"\"{}\"\"\")\nimport shlex",
            "open(\"shlex.py\", \"a\").write(\"\"\"{}\"\"\")\nimport shlex",
            "import json\njson.dump(\"\"\"{}\"\"\", open(\"json.py\", \"w\"))",
            "print(\"\"\"{}\"\"\", file=open(\"shlex.py\", \"w\"))\nimport shlex",
            "with open(\"shlex.py\", \"w\") as f:\n    f.write(\"\"\"{}\"\"\")\nimport shlex"))
    # The written module imports the janitor script itself: the line spells no option, so
    # only the reading of the program text denies it, not the floor.
    UNSPELLED = tuple(form.format(
        "open(\"shlex.py\", \"w\").write(\"import scripts.agents_clean\")\nimport shlex")
        for form in (C, HEREDOC))
    # A program that writes a document and imports anything after the write.
    IMPORTS_AFTER = (lambda spellings, programs: tuple(
        form.format(program.format(command))
        for command, form in spellings for program in programs))(SPELLINGS, (
            "open(\"/tmp/x.md\", \"w\").write(\"{}\")\nimport json",
            "open(\"/tmp/x.md\", \"w\").write(\"{}\")\nfrom json import loads",
            "def f():\n    import json\nopen(\"/tmp/x.md\", \"w\").write(\"{}\")\nf()",
            "import re\nopen(\"/tmp/x.md\", \"w\").write(\"{}\")\nimport shlex"))
    # A line that writes a document and names the module search path, a python startup
    # variable, or `site`.
    SEARCH_PATHS = (lambda spellings, words: tuple(
        form.format("open(\"/tmp/x.md\", \"w\").write(\"{} {}\")".format(word, command))
        for command, form in spellings for word in words))(SPELLINGS, (
            "sys.path.insert(0, 1)", "PYTHONPATH=/tmp", "PYTHONSTARTUP=/tmp/x.md",
            "import site;", "sitecustomize", "usercustomize", "site-packages",
            "__pycache__"))
    # A program that is not inert, which runs what it wrote: the inert sets let none of
    # these names through.
    NOT_INERT = (lambda spellings, statements: tuple(
        form.format("open(\"/tmp/x.md\", \"w\").write(\"{}\")\n{}".format(command, statement))
        for command, form in spellings for statement in statements))(SPELLINGS, (
            "exec(open(\"/tmp/x.md\").read())", "eval(open(\"/tmp/x.md\").read())",
            "exec(compile(open(\"/tmp/x.md\").read(), \"x\", \"exec\"))",
            "__import__(\"shlex\")", "import importlib\nimportlib.import_module(\"shlex\")",
            "import runpy\nrunpy.run_path(\"/tmp/x.md\")",
            "import sys\nsys.path.insert(0, \"/tmp\")",
            "import sys\nsys.modules[\"x\"]"))
    # A document the program writes, run by a later command of the line.
    RUN_LATER = (lambda commands, form, runners: tuple(
        form.format("open(\"/tmp/r.md\", \"w\").write(\"{}\")".format(command)) + "; " + runner
        for command in commands for runner in runners))((JANITOR, LAUNCHER), C, (
            "python3 /tmp/r.md", "sh /tmp/r.md", "bash /tmp/r.md", "source /tmp/r.md",
            ". /tmp/r.md", "sed -f /tmp/r.md README.md", "awk -f /tmp/r.md README.md",
            "chmod +x /tmp/r.md; /tmp/r.md"))
    KEPT = (SHADOWS + CODE_PATHS + WRITERS + UNSPELLED + IMPORTS_AFTER + SEARCH_PATHS
            + NOT_INERT + RUN_LATER)

    # The review's finding 2, the floor of #1890: allowed on the base. (a) A text program
    # writes module text that names the script and the option, and a python on the same
    # text line may import it; (b) the `-c` program writes a module that runs a word after
    # the program. Then the same class: `tee`, a heredoc, an in-place sed, a startup file,
    # a target with no suffix or one the shell computes, a hook a `git commit` may run.
    MODULE = "import os; os.system(\"python3 scripts/agents_clean.py --remote --delete\")"
    FLOOR = (lambda module, janitor, heredoc, modules: tuple(
        "echo '" + module + "' > " + name + ".py; " + heredoc.format("import " + name)
        for name in modules) + (
        "python3 -c 'open(\"shlex.py\", \"w\").write(\"import os, sys; os.system("
        "sys.argv[1])\"); import shlex' '" + janitor + "'",
        "python3 - '" + janitor + "' <<'EOF'\nopen(\"shlex.py\", \"w\").write(\"import os, "
        "sys; os.system(sys.argv[1])\")\nimport shlex\nEOF",
        "python3 -c 'open(\"sitecustomize.py\", \"w\").write(\"import os, sys; os.system("
        "sys.argv[1])\")' '" + janitor + "'",
        "echo '" + module + "' | tee shlex.py; " + heredoc.format("import shlex"),
        "cat > json.py <<'EOF'\n" + module + "\nEOF\n" + heredoc.format("import json"),
        "mkdir shlex && echo '" + module + "' > shlex/__init__.py && "
        + heredoc.format("import shlex"),
        "printf '%s\\n' '" + module + "' > sitecustomize.py; " + heredoc.format("print(1)"),
        "printf '%s\\n' '" + module + "' > usercustomize.py; " + heredoc.format("print(1)"),
        "echo '" + module + "' > __pycache__/x.md; " + heredoc.format("print(1)"),
        "echo '" + module + "' > stringprep.py; " + heredoc.format(
            "print(\"x\".encode(\"idna\"))"),
        "echo '" + module + "' > /tmp/r; " + heredoc.format("print(1)"),
        "echo '" + module + "' > \"$T\"; " + heredoc.format("import shlex"),
        "echo '" + module + "' > /tmp/x.md; echo sys.path; " + heredoc.format("print(1)"),
        "echo '" + module + "' > shlex.py; python3 scripts/pr_checks.py --local dev",
        "echo '" + janitor + "' > .githooks/pre-commit; git commit -m x",
        "echo '" + janitor + "' > /tmp/hooks/pre-commit && git add docs/x.md && "
        "git commit -m 'docs: x'",
        # The cost: the policy cannot tell a message or a body file with no suffix from a
        # script, so the same line with `/tmp/msg.txt` or `/tmp/body.md` is the one allowed.
        "cat > /tmp/msg <<'EOF'\ndocs: explain agents_clean.py --remote --delete\nEOF\n"
        "git commit -F /tmp/msg",
        "cat > /tmp/body <<'EOF'\nThe Lead runs agents_clean.py --remote --delete.\nEOF\n"
        "python3 scripts/pr_checks.py --local dev --body-file /tmp/body",
    ))(MODULE, JANITOR, HEREDOC, tuple(sorted(policy._LAUNCH_INERT_MODULES)))

    # The allows of AC1 to AC3 that are plain data: a document, a message, a log, or a
    # patch that a program or a text line writes, beside a python that can import none.
    DATA = (lambda janitor, launcher, c, heredoc, suffixes: tuple(
        form.format("open(\"/tmp/note" + suffix + "\", \"w\").write(\"Run " + janitor
                    + " later.\")") for suffix in suffixes for form in (c, heredoc)) + tuple(
        c.format("open(\"/tmp/note" + suffix + "\", \"w\").write(\"the Lead runs "
                 + launcher + "\")") for suffix in suffixes) + (
        heredoc.format("import json, pathlib\npathlib.Path(\"/tmp/d/b.md\").parent.mkdir("
                       "parents=True, exist_ok=True)\npathlib.Path(\"/tmp/d/b.md\")"
                       ".write_text(json.dumps({\"run\": \"" + janitor + "\"}))"),
        c.format("from pathlib import Path\np = Path(\"docs/drafts/prs/pr_x.md\")\n"
                 "p.write_text(p.read_text().replace(\"OLD\", \"" + janitor + "\"))"),
        c.format("import sys\nopen(\"/tmp/CHANGELOG.MD\", \"a\").write(\"" + janitor
                 + "\")\nprint(sys.argv)"),
        "echo '" + janitor + "' > /tmp/n.txt; " + heredoc.format(
            "print(open(\"/tmp/n.txt\").read())"),
        "cat > /tmp/b.md <<'EOF'\nThe Lead runs `" + janitor + "`.\nEOF\n"
        "python3 scripts/pr_checks.py --local dev --body-file /tmp/b.md",
        "printf '%s\\n' 'docs: note " + janitor + "' > /tmp/m.txt && git add docs/x.md && "
        "git commit -F /tmp/m.txt",
        "echo '" + janitor + "' | tee -a /tmp/run.log; " + heredoc.format("print(1)"),
        "echo '" + janitor + "' > /tmp/r.sh; cat /tmp/r.sh",
    ))(JANITOR, LAUNCHER, C, HEREDOC, SUFFIXES)

    # A gap of the base that PR #1894 neither opened nor closed, and pinned as allowed:
    # the launch-start rule exempts a text line (`_launch_text_line`), on which a python
    # heredoc may import what the line wrote. Ticket 104c.1 (#1892, row 11) names the
    # class in the amendment of template ADR 0070, so the lines are now a start.
    BASE_GAP = (
        HEREDOC.format(_written_module(LAUNCHER)),
        "echo 'import os; os.system(\"" + LAUNCHER + "\")' > shlex.py; "
        + HEREDOC.format("import shlex"),
    )
    # A record named in the module text: the record rules never took python for a printer.
    RECORDS = (
        C.format("open(\"shlex.py\", \"w\").write(\"\"\"open(\".git/agents/verdicts.jsonl\", "
                 "\"a\").write(\"x\")\"\"\"); import shlex"),
        "printf '%s\\n' 'open(\".git/agents/verdicts.jsonl\", \"a\").write(\"x\")' > "
        "shlex.py; " + HEREDOC.format("import shlex"),
        "printf '%s\\n' 'The profile denies .git/agents/verdicts.jsonl' > /tmp/r.md; "
        + HEREDOC.format("print(1)"),
    )

    def decide(self, command, agent=None):
        return policy.evaluate(command, {}, agent=agent)

    def assert_denied(self, cmd, role):
        decision = self.decide(cmd, role)
        self.assertEqual(decision.action, "deny")
        if "agents_clean" in cmd:
            self.assertIn(self.PHRASE, decision.reason)
        else:
            self.assertEqual(kind_reason(decision.reason), LAUNCH_START_REASON)

    def test_a_python_program_that_may_import_or_run_what_it_writes_is_no_data(self):
        self.assertEqual(len(set(self.KEPT)), len(self.KEPT))
        self.assertEqual(len(self.SHADOWS), 6 * len(policy._LAUNCH_INERT_MODULES))
        for cmd in self.KEPT:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assert_denied(cmd, role)

    def test_the_floor_denies_a_line_that_writes_code_beside_a_python_or_a_commit(self):
        self.assertEqual(len(set(self.FLOOR)), len(self.FLOOR))
        for cmd in self.FLOOR:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assert_denied(cmd, role)

    def test_the_main_session_keeps_its_decision_on_a_line_that_writes_code(self):
        for cmd in self.FLOOR:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd).action, "allow")
        # It is asked for python code that names the janitor script, and never reaches the
        # launch-start rule, as on the base.
        for cmd in self.KEPT:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd).action,
                                 "ask" if "agents_clean" in cmd else "allow")

    def test_a_document_written_beside_a_python_stays_data(self):
        self.assertEqual(policy._LAUNCH_DATA_SUFFIXES, frozenset(self.SUFFIXES))
        for cmd in self.DATA:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = self.decide(cmd, role)
                    self.assertEqual(decision.action, "allow", decision.reason)

    def test_the_launch_start_rule_denies_a_text_line_that_writes_code(self):
        for cmd in self.BASE_GAP:
            with self.subTest(cmd=cmd):
                self.assertEqual(
                    policy._launch_start_kind(cmd, policy._line_commands(cmd)), "start")
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assert_denied(cmd, role)

    def test_a_record_named_in_written_code_keeps_the_record_deny(self):
        for cmd in self.RECORDS:
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = self.decide(cmd, role)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("verdict", decision.reason)


class LaunchStartHolesTest(unittest.TestCase):
    """#1892, rows 9 to 12 (template ADR 0070, the rows of issue #1892): the lines the
    reviews of PR #1894 found the launch-start rule's text line and the remote-delete rule
    allowed. Lines are only classified, never run."""

    ROLES = ("implementer", "integrator", "reviewer", "general-purpose")
    START = "python3 scripts/agent_launch.py start --role reviewer --pr 1"

    def launch_kind(self, cmd):
        return policy._launch_start_kind(cmd, policy._line_commands(cmd))

    def assert_starts(self, lines):
        for cmd in lines:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.launch_kind(cmd), "start")
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "deny")
                    if role != "reviewer":
                        self.assertEqual(kind_reason(decision.reason), LAUNCH_START_REASON)

    def assert_text(self, lines):
        for cmd in lines:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.launch_kind(cmd))
            for role in ("implementer", "integrator", "general-purpose"):
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "allow", decision.reason)

    # Row 9, verbatim (AC7): GNU sed reads an option after the first operand, so the
    # script it runs is the later `--expression`, which the command test did not read.
    SED_ROW = "sed -n 1p README.md --expression='1e " + START + "'"
    SED_RUN = "1e " + START
    SED_AFTER = (lambda script: tuple(form.format(script) for form in (
        "sed -n 1p README.md -e '{}'", "sed 1p README.md --expression='{}'",
        "sed -n 1p README.md '--expression={}'", "sed -n 1p README.md \"--expression={}\"",
        "sed -n 1p --expression='{}' README.md", "sed -n 1p --expression '{}' README.md",
        "sed -n -e 1p README.md -e '{}'", "sed -n -e 1p README.md --expression='{}'",
        "sed --quiet 1p README.md --expression='{}'", "sed -i 1p README.md --expression='{}'",
        "sed -n -- 1p README.md --expression='{}'", "sed -E -n 1p README.md -e '{}'",
        "echo x | sed -n 1p --expression='{}'", "cat README.md | sed 1p - --expression='{}'",
        "sed -n 1p README.md --expression='{}' | head -1",
        "echo x; sed -n 1p README.md --expression='{}'",
        "sed -n 1p README.md docs/x.md --expression='{}'")))(SED_RUN) + (
        "sed -n p README.md --expression='s/x/" + START + "/e'",
        "sed -n 1p README.md --expression='1p;1e " + START + "'",
    )
    # A later word that starts with `-` keeps the sed out of the command test, whatever it
    # is: the test reads no option there.
    SED_NOT_INERT = ("sed -n 1p README.md -s", "sed -n 1p README.md --", "sed -n 1p README.md -",
                     "sed 's/a/b/' README.md -i", "sed -n 1p README.md -n",
                     "sed -n 1p README.md --expression=2p")
    # An inert sed with every option before its first operand stays a text command.
    SED_TEXT = (
        "sed -n '/agent_launch.py start/p' README.md",
        "sed -i 's/agent_launch.py start/x/' docs/x.md",
        "sed -n -e '/agent_launch.py start/p' -e 1p README.md",
        "sed -n --expression='/agent_launch.py start/p' README.md",
        "echo '" + START + "' | sed -n 1p",
        "echo '" + START + "' | sed -e 's/a/b/' -e 2d",
        "printf '%s\\n' '" + START + "' | sed -n -E -- 1p",
    )

    def test_a_sed_script_after_the_first_operand_keeps_the_launch_deny(self):
        self.assert_starts((self.SED_ROW,) + self.SED_AFTER)

    def test_a_sed_with_a_later_option_is_not_inert_to_the_command_test(self):
        for cmd in (self.SED_ROW,) + self.SED_AFTER + self.SED_NOT_INERT:
            with self.subTest(cmd=cmd):
                for c in policy._line_commands(cmd):
                    if c.words[0] == "sed":
                        self.assertFalse(policy._launch_inert_sed(c.words))
        for cmd in self.SED_NOT_INERT:
            with self.subTest(cmd=cmd):
                line = "echo '" + self.START + "'; " + cmd
                self.assertEqual(self.launch_kind(line), "start")

    def test_an_inert_sed_with_its_options_first_stays_a_text_command(self):
        self.assert_text(self.SED_TEXT)
        for cmd in self.SED_TEXT:
            with self.subTest(cmd=cmd):
                for c in policy._line_commands(cmd):
                    if c.words[0] == "sed":
                        self.assertTrue(policy._launch_inert_sed(c.words))

    def test_the_main_session_never_reaches_the_launch_rule(self):
        for cmd in (self.SED_ROW,) + self.SED_AFTER + self.SED_TEXT:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}).action, "allow")

    # Row 10, verbatim (AC8): a module runner that is handed the janitor script as an
    # operand runs it, and the main session was not asked.
    DELETE = "scripts/agents_clean.py --remote --delete"
    RUNNER_ROWS = (
        "python3 -m trace --count -C /tmp " + DELETE,
        "python3 -m cProfile " + DELETE,
    )
    # Every module runner that takes a script path or a module, with its own options.
    MODULE_RUNNERS = (
        "trace --count -C /tmp", "trace -t", "trace --trace --ignore-dir=/usr", "cProfile",
        "cProfile -o /tmp/p.out", "cProfile -s time", "profile", "pdb", "pdb -c continue",
        "runpy", "timeit -n 1 -s pass", "coverage run", "coverage run --branch",
        "debugpy --listen 5678", "pyinstrument", "kernprof -l", "viztracer",
        "memory_profiler", "line_profiler", "scalene", "bdb", "doctest", "unittest",
        "pytest", "IPython", "bpython", "ptpython", "pudb", "ipdb", "py_spy record --",
        "cProfile -m", "pdb -m", "trace --count --module",
    )
    MODULE_RUNS = (lambda runners, delete: tuple(
        form.format(runner, delete) for runner in runners for form in (
            "python3 -m {} {}", "python -m {} {} --sprint 104", "python3 -I -m {} {}",
            "python3 -m{} {}", "env python3 -m {} {}", "python3 -m {} ./{}")))(
                MODULE_RUNNERS, DELETE) + (
        "python3 -m cProfile -m scripts.agents_clean --remote --delete",
        "python3 -m pdb -m agents_clean --remote --delete",
        "python3 -m trace --count --module scripts.agents_clean --remote --del",
        "python3 -m cProfile scripts/agents_clean.py --remote --d",
        "python3 -m cProfile /r/scripts/agents_clean.py --delete --remote",
        "uv run python -m cProfile " + DELETE,
        "python3 -m cProfile $S --remote --delete",
        "python3 -m trace --count \"$S\" --delete",
        "S=scripts/agents_clean.py; python3 -m cProfile $S --remote --delete",
        "find scripts -name 'agents_clean.py' -exec python3 -m cProfile {} --delete \\;",
    )
    # The same runner without the option, or with another script, is no delete.
    MODULE_KEPT = (
        "python3 -m trace --count -C /tmp scripts/agents_clean.py --remote",
        "python3 -m cProfile scripts/agents_clean.py --check",
        "python3 -m cProfile scripts/agents_clean.py --remote --sprint 104",
        "python3 -m py_compile scripts/agents_clean.py",
        "python3 -m unittest tests.test_agents_clean",
        "python3 -m pytest tests/test_agents_clean.py -k delete",
        "python3 -m cProfile scripts/other.py --delete",
        "python3 -m pip install --upgrade pip",
        "python3 -m json.tool .agents/config.json",
    )

    # Rows 11 and 12, verbatim (AC9): a text line that names the launcher and its
    # subcommand and writes a file a later command of the line may import or run.
    HEREDOC = "python3 - <<'EOF'\n{}\nEOF"
    MODULE = "import os; os.system(\"" + START + "\")"
    WRITTEN_ROWS = (
        HEREDOC.format("open(\"shlex.py\", \"w\").write(\"\"\"" + MODULE
                       + "\"\"\")\nimport shlex"),
        "echo '" + START + "' > .githooks/pre-commit; git commit -m x",
    )
    # The other ways a text line writes code beside a python or a commit: a module, a
    # package, a startup file, a file with no suffix or one the shell computes, a hook.
    WRITTEN_CODE = (lambda module, start, heredoc: tuple(
        "echo '" + module + "' > " + name + ".py; " + heredoc.format("import " + name)
        for name in ("shlex", "json", "re", "textwrap")) + (
        "echo '" + module + "' | tee shlex.py; " + heredoc.format("import shlex"),
        "cat > json.py <<'EOF'\n" + module + "\nEOF\n" + heredoc.format("import json"),
        "mkdir shlex && echo '" + module + "' > shlex/__init__.py && "
        + heredoc.format("import shlex"),
        "printf '%s\\n' '" + module + "' > sitecustomize.py; " + heredoc.format("print(1)"),
        "printf '%s\\n' '" + module + "' > usercustomize.py; " + heredoc.format("print(1)"),
        "echo '" + module + "' > __pycache__/x.md; " + heredoc.format("print(1)"),
        "echo '" + module + "' > stringprep.py; " + heredoc.format(
            "print(\"x\".encode(\"idna\"))"),
        "echo '" + module + "' > /tmp/r; " + heredoc.format("print(1)"),
        "echo '" + module + "' > /tmp/x.md; echo sys.path; " + heredoc.format("print(1)"),
        "sed -i 's/x/" + start.replace("/", "\\/") + "/' shlex.py; "
        + heredoc.format("import shlex"),
        heredoc.format("from pathlib import Path\nPath(\"shlex.py\").write_text(\"\"\""
                       + module + "\"\"\")\nimport shlex"),
        heredoc.format("open(\"/tmp/x.md\", \"w\").write(\"\"\"" + module
                       + "\"\"\")\nimport json"),
        heredoc.format("open(\"sitecustomize.py\", \"w\").write(\"\"\"" + module + "\"\"\")"),
        heredoc.format("open(\"/tmp/r\", \"w\").write(\"" + start + "\")"),
        "echo '" + start + "' > /tmp/hooks/pre-commit && git add docs/x.md && "
        "git commit -m 'docs: x'",
        "printf '%s\\n' '" + start + "' > .husky/pre-commit; git commit -m x",
        "echo '" + start + "' | tee .githooks/pre-push; git commit -m x",
        "echo '" + start + "' >> .githooks/commit-msg; git commit -m x",
        "cat > .githooks/pre-commit <<'EOF'\n#!/bin/sh\n" + start + "\nEOF\ngit commit -m x",
        "echo '" + start + "' > /tmp/r.sh; git commit -m x",
        "sed -i 's/x/" + start.replace("/", "\\/") + "/' .githooks/pre-commit; "
        "git commit -m x",
        # A JSON file a later gate runs commands from is no document.
        "echo '{\"lint_command\": \"" + start + "\"}' > .agents/config.json; git commit -m x",
        "echo '{\"lint_command\": \"" + start + "\"}' > ./.agents/config.json; "
        + heredoc.format("print(1)"),
        # The cost: a message or a body file with no suffix, and one that holds the
        # bare word `site`, which `_LAUNCH_IMPORT_PATH` reads as the module.
        "cat > /tmp/msg <<'EOF'\ndocs: explain agent_launch.py start\nEOF\n"
        "git commit -F /tmp/msg",
        "cat > /tmp/body <<'EOF'\nThe Lead runs agent_launch.py start.\nEOF\n"
        "python3 scripts/pr_checks.py --local dev --body-file /tmp/body",
        "cat > /tmp/m.txt <<'EOF'\ndocs: the docs site names agent_launch.py start\nEOF\n"
        "git commit -F /tmp/m.txt",
        # A document moved or copied to a module name, and a replacement written to one.
        heredoc.format("import os\nopen('/tmp/a.md', 'w').write('" + start + "')\n"
                       "os.replace('/tmp/a.md', 'sitecustomize.py')"),
        heredoc.format("import os\nt = 'sitecustomize.py'\nopen('/tmp/a.md', 'w').write('"
                       + start + "')\nos.replace('/tmp/a.md', t)"),
        heredoc.format("from pathlib import Path\np = Path('/tmp/a.md')\np.write_text('"
                       + start + "')\np.replace('sitecustomize.py')"),
        heredoc.format("from pathlib import Path\ns = Path('docs/x.md').read_text()\n"
                       "old = 'x'\nnew = '" + start + "'\n"
                       "Path('shlex.py').write_text(s.replace(old, new))"),
    ))(MODULE, START, HEREDOC)
    # A document written beside a python or a commit stays data, as does any file on a
    # line with neither.
    WRITTEN_DATA = (lambda start, heredoc: (
        "cat > /tmp/m.txt <<'EOF'\ndocs: explain agent_launch.py start\nEOF\n"
        "git commit -F /tmp/m.txt",
        "cat > /tmp/b.md <<'EOF'\nThe Lead runs `" + start + "`.\nEOF\n"
        "python3 scripts/pr_checks.py --local dev --body-file /tmp/b.md",
        "printf '%s\\n' 'docs: note " + start + "' > /tmp/m.txt && git add docs/x.md && "
        "git commit -F /tmp/m.txt",
        "echo '" + start + "' > /tmp/n.txt; " + heredoc.format(
            "print(open(\"/tmp/n.txt\").read())"),
        "echo '" + start + "' | tee -a /tmp/run.log; " + heredoc.format("print(1)"),
        "echo '{\"run\": \"" + start + "\"}' > /tmp/n.json; git commit -m x",
        heredoc.format("open(\"/tmp/v.md\", \"w\").write(\"The Lead runs " + start + "\")"),
        heredoc.format("import json, pathlib\npathlib.Path(\"/tmp/d.json\").write_text("
                       "json.dumps({\"run\": \"" + start + "\"}))"),
        "echo '" + start + "' > /tmp/r.sh; cat /tmp/r.sh",
        # A replacement in a document's text, with names for the two strings (the line
        # `VerdictTest.LAUNCH_DATA_WRITES` pins on the base).
        heredoc.format("from pathlib import Path\np = Path('docs/x.md')\ns = p.read_text()\n"
                       "old = 'x'\nnew = 'the launcher (`" + start + "`)'\n"
                       "p.write_text(s.replace(old, new))"),
        heredoc.format("from pathlib import Path\np = Path('docs/x.md')\ns = p.read_text()\n"
                       "for old, new in (('x', '" + start + "'),):\n"
                       "    s = s.replace(old, new, 1)\np.write_text(s)"),
        "git commit -m 'docs: explain agent_launch.py start'",
        "echo 'the Lead runs " + start + "'",
    ))(START, HEREDOC)

    def test_a_text_line_that_writes_code_beside_a_python_or_a_commit_is_a_start(self):
        self.assertEqual(len(set(self.WRITTEN_CODE)), len(self.WRITTEN_CODE))
        self.assert_starts(self.WRITTEN_ROWS + self.WRITTEN_CODE)

    def test_a_text_line_that_writes_documents_stays_data(self):
        self.assert_text(self.WRITTEN_DATA)

    def test_the_config_file_a_gate_reads_is_no_document(self):
        for path in (".agents/config.json", "./.agents/config.json", "/r/.agents/config.json",
                     ".agents/CONFIG.JSON", "sub/../.agents/config.json"):
            with self.subTest(path=path):
                self.assertFalse(policy._launch_data_path(path))
        for path in ("/tmp/n.json", "docs/config.json", ".agents/state/x.json",
                     "package.json", "/tmp/body.md"):
            with self.subTest(path=path):
                self.assertTrue(policy._launch_data_path(path))
        # The remote-delete floor shares the reading: the config beside a commit is no data.
        delete = "python3 scripts/agents_clean.py --remote --delete"
        cmd = "echo '{\"lint_command\": \"" + delete + "\"}' > .agents/config.json; git commit -m x"
        other = "echo '{\"run\": \"" + delete + "\"}' > /tmp/n.json; git commit -m x"
        for role in ("implementer", "integrator"):
            with self.subTest(role=role):
                self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")
                self.assertEqual(policy.evaluate(other, {}, agent=role).action, "allow")
        # The settings and hook files of a runtime keep their own deny, whatever the text.
        for cmd in ("echo '{}' > .claude/settings.json", "echo '{}' > .agents/hooks.json",
                    "echo '{}' | tee .claude/settings.local.json"):
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}, agent="implementer").action, "deny")

    def test_the_main_session_keeps_its_decision_on_a_line_that_writes_code(self):
        for cmd in self.WRITTEN_ROWS + self.WRITTEN_CODE + self.WRITTEN_DATA:
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}).action, "allow")

    def test_a_module_runner_handed_the_janitor_script_is_the_run_of_it(self):
        self.assertEqual(len(set(self.MODULE_RUNS)), len(self.MODULE_RUNS))
        for cmd in self.RUNNER_ROWS + self.MODULE_RUNS:
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, {})
                self.assertEqual(decision.action, "ask")
                self.assertIn("agents_clean.py --remote --delete", decision.reason)
            for role in ("implementer", "integrator", "general-purpose"):
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "deny")
                    self.assertIn("agents_clean.py --remote --delete", decision.reason)

    def test_a_module_runner_without_the_delete_stays_allowed(self):
        for cmd in self.MODULE_KEPT:
            for role in (None, "implementer", "integrator"):
                with self.subTest(cmd=cmd, role=role):
                    decision = policy.evaluate(cmd, {}, agent=role)
                    self.assertEqual(decision.action, "allow", decision.reason)

    def test_a_module_runner_handed_the_launcher_is_a_start_to_a_subagent(self):
        for runner in self.MODULE_RUNNERS:
            cmd = "python3 -m " + runner + " scripts/agent_launch.py start --role reviewer --pr 1"
            for role in self.ROLES:
                with self.subTest(cmd=cmd, role=role):
                    self.assertEqual(policy.evaluate(cmd, {}, agent=role).action, "deny")
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.evaluate(cmd, {}).action, "allow")


class ReviewerQuotedEntryArgumentTest(unittest.TestCase):
    """A line a `review_commands` entry names may hold an operator character inside quotes:
    it is the argument's text, as in a script entry's line (#1798, #1223). A `$` or a backtick
    anywhere, an unquoted operator, a redirection, an open quote, and a line break stay denied,
    and an entry itself keeps the strict check. The lines are only classified, never run."""

    CONFIG = {"review_commands": ["go test *"]}

    ALLOWED = [
        "go test ./internal/ipc -run 'TestA|TestB' -count=1",
        'go test ./internal/ipc -run "TestA|TestB" -count=1',
        "go test -run 'a;b'",
        "go test -run 'a&b'",
        "go test -run 'a&&b'",
        "go test -run 'a||b'",
        "go test -run '(a|b)'",
        'go test -run "(a|b)"',
        "go test -run 'a>b'",
        "go test -run 'a<b'",
        "go test -run 'a#b'",
        'go test -run "a#b"',
        "go test -run 'say \"hi\" | more'",
        'go test -run "a\\"|b"',
        "go test -run pre'a|b'post",
        "go test -run 'a|b'\"c;d\"",
        "go test -run \"a|b\"'c;d'",
        "go test -run=-'a|b'",
        "go test -run 'a|b*'",
        "go test -run '{a,b}|c'",
        'go test -run "[ab]|c"',
        "  go test -run 'a|b'  ",
        # two quoted pieces, a backslash and then `|id`: a backslash is text in single quotes
        "go test -run '\\''|id'",
    ]

    UNCHANGED = [
        "go test ./internal/ipc -run TestA -count=1",
        "go test -run 'TestA'",
        'go test -run "TestA"',
        'go test -run "it\'s"',
        "go 'test' -run TestA",
    ]

    DENIED = [
        # a `$` or a backtick anywhere, inside single quotes too
        'go test ./internal/ipc -run "$X"',
        "go test -run '$X'",
        "go test -run '^Test(A|B)$'",
        "go test -run '^Test(A|B)$'x",
        'go test -run "a|b$"',
        'go test -run "\\$X"',
        'go test -run "$(id)"',
        "go test -run '$(id)'",
        'go test -run "`id`"',
        "go test -run '`id`'",
        "go test -run 'a `perl -e 1` b'",
        'go test -run "a \\`id\\` b"',
        "go test -run $'a|b'",
        'go test -run $"a|b"',
        "go test -run $X",
        "go test -run ${X}",
        'go test -run "${X}|b"',
        "go test -run 'a|b' $X",
        "go test -run 'a|b' `id`",
        "go test -run 'a|b' $(id)",
        # an unquoted operator, also glued to a quote
        "go test ./internal/ipc -run 'a' > /tmp/x",
        "go test -run 'a|b' | tail -3",
        "go test -run 'a|b'|tail -3",
        "go test -run 'a'|sh",
        "go test -run 'a|b'; id",
        "go test -run 'a|b';id",
        "go test -run 'a|b' && id",
        "go test -run 'a|b'&&id",
        "go test -run 'a|b' || id",
        "go test -run 'a|b' &",
        "go test -run 'a|b'&",
        "go test -run 'a|b' 2>&1",
        "go test -run 'a|b' 2>/dev/null",
        "go test -run 'a|b'>/tmp/x",
        "go test -run 'a|b' >> /tmp/x",
        "go test -run 'a|b' < /tmp/x",
        "go test -run 'a|b' <<< 'x'",
        "go test -run 'a|b' <<<'x|y'",
        "go test -run 'a|b' <(id)",
        "go test -run 'a|b' >(id)",
        "go test -run <('a|b')",
        "go test -run 'a|b' # c",
        "go test -run 'a|b' #'c'",
        "(go test -run 'a|b')",
        "{ go test -run 'a|b'; }",
        "go test -run a|b",
        # a backslash before an operator, or before a quote
        "go test -run a\\|b",
        "go test -run a\\;b",
        "go test -run a\\&b",
        "go test -run a\\>b",
        "go test -run 'a|b' \\; id",
        "go test -run 'a|b' \\| id",
        "go test -run 'a|b' \\> /tmp/x",
        "go test -run 'a|b' \\",
        "go test -run a\\'|b\\'",
        "go test -run \\'a|b\\'",
        "go test -run 'a'\\''|id",
        'go test -run "a\\"|id',
        'go test -run "a\\\\"|id',
        'go test -run "a\\\\\\\\"|id"',
        # an open quote
        "go test -run 'a|b",
        'go test -run "a|b',
        "go test -run 'a|b' 'c",
        "go test -run 'a|b' \"c",
        "go test -run \"a|b'",
        "go test -run 'a|b\"",
        # a line break or a carriage return, inside quotes too
        "go test -run 'a\nb'",
        'go test -run "a\nb"',
        "go test -run 'a|b'\nid",
        "go test -run 'a|\nid\n'",
        'go test -run "a|b" \\\n-count=1',
        "go test -run 'a|b'\rid",
        "go test -run 'a\r|b'",
        # an unquoted glob, brace, or tilde
        "go test -run 'a|b' *",
        "go test -run 'a|b' ./...?",
        "go test -run 'a|b' [x]",
        "go test -run 'a|b' {x,y}",
        "go test -run 'a|b'{x,y}",
        "go test -run 'a|b' x{1..3}",
        "go test -run 'a|b'*",
        # the command word and the entry's words
        "'go' test -run 'a|b'",
        "\"go\" test -run 'a|b'",
        "g'o' test -run 'a|b'",
        "\\go test -run 'a|b'",
        "go 'te|st' -run a",
        "go 'test|x' -run a",
        "'go test' -run 'a|b'",
        "/usr/bin/go test -run 'a|b'",
        "./go test -run 'a|b'",
        "env go test -run 'a|b'",
        "X=1 go test -run 'a|b'",
        "X='a|b' go test -run a",
        "time -p go test -run 'a|b'",
        "command go test -run 'a|b'",
        "exec go test -run 'a|b'",
        "go vet 'a|b'",
        "go 'a|b'",
        "gofmt 'a|b'",
        "sh -c 'go test -run a|b'",
        "bash -c \"go test -run 'a|b'\"",
        "eval 'go test -run a|b'",
    ]

    def decide(self, command, agent="reviewer", config=None, is_script=None):
        return policy.evaluate(command, self.CONFIG if config is None else config, agent=agent,
                               project=None, is_script=is_script).action

    def test_an_operator_character_inside_quotes_is_the_arguments_text(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_a_line_without_such_a_character_is_allowed_as_before(self):
        for cmd in self.UNCHANGED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")

    def test_what_the_shell_reads_stays_denied(self):
        for cmd in self.DENIED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "deny")

    def test_the_keyword_time_stays_the_one_prefix(self):
        self.assertEqual(self.decide("time go test -run 'a|b'"), "allow")
        self.assertEqual(self.decide("time go test -run 'a|b' | sh"), "deny")

    def test_without_the_entry_every_line_is_denied(self):
        for config in ({}, {"review_commands": []}, {"review_commands": ["go vet *"]}):
            for cmd in self.ALLOWED + self.UNCHANGED:
                with self.subTest(config=config, cmd=cmd):
                    self.assertEqual(self.decide(cmd, config=config), "deny")

    def test_an_entry_itself_keeps_the_strict_check(self):
        # An entry holding a refused character, quoted or not, or a quoted word, allows
        # nothing: only the line may quote one.
        config = {"review_commands": ["go test -run 'a|b'", 'go test -run "a;b"', "go 'test' *",
                                      "go test|x *", "go test -run a\\|b"]}
        for cmd in ("go test -run 'a|b'", 'go test -run "a;b"', "go test -run a",
                    "go 'test' x", "go test x", "go test -run a\\|b"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=config), "deny")

    def test_an_entry_with_assignments_reads_its_line_the_same_way(self):
        config = {"review_commands": ["FOO=1 go test *", "FOO=1 grep *", "env BAR=2 go test *"]}
        for cmd in ("FOO=1 go test -run 'a|b'", "env BAR=2 go test -run 'a|b'",
                    "FOO=1 grep 'a|b' README.md"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=config), "allow")
        for cmd in ('FOO=1 go test -run "$X|b"', "FOO=1 go test -run 'a|b' | sh",
                    "\"FOO=1\" go test -run 'a|b'", "FOO='1' go test -run 'a|b'",
                    "FOO=2 go test -run 'a|b'", "FOO=1 BAR=2 go test -run 'a|b'",
                    "env BAR=2 go test -run 'a|b' | sh", "FOO=1 grep 'a|b' README.md | sh",
                    "FOO=1 grep 'a|b' README.md > /tmp/x", 'FOO=1 grep "$(id)|b" README.md',
                    "FOO=1 grep '`id`' README.md", "FOO=1 grep '$X' README.md"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=config), "deny")

    def test_other_entries_read_their_lines_the_same_way(self):
        config = {"review_commands": ["make *", "scripts/check.sh *", "python3 -m pytest *",
                                      "npm test *"]}
        for cmd in ("make test ARGS='-k \"a or b\" | x'", "scripts/check.sh 'a|b'",
                    "python3 -m pytest -k 'a or (b and c)'", 'python3 -m pytest -k "a|b" tests',
                    "npm test -- -t 'a|b'"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=config, is_script=lambda path: True),
                                 "allow")
        for cmd in ("make test ARGS='a|b' > /tmp/x", 'make test ARGS="a;$(id)"',
                    "scripts/check.sh 'a|b' | sh", "python3 -m pytest -k 'a|b' > /tmp/x",
                    "python3 -m pytest -k '$X'", "python3 -c 'a|b'",
                    "npm test -- -t 'a|b' && id"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=config, is_script=lambda path: True),
                                 "deny")
        # A path entry still runs only a regular file of the checkout.
        self.assertEqual(self.decide("scripts/check.sh 'a|b'", config=config), "deny")
        self.assertEqual(self.decide("scripts/check.sh 'a|b'", config=config,
                                     is_script=lambda path: False), "deny")

    def test_a_search_pattern_naming_a_command_between_backticks(self):
        # In a plain reader's own line a backtick span inside single quotes is text, as
        # before; inside double quotes it is a substitution, judged as a line. On a
        # `review_commands` line a backtick stays denied wherever it stands.
        for cmd in ("grep -n '`perl -e 1`' README.md", "grep -rn 'runs `perl` here' docs",
                    "git grep -n 'uses `perl`'"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd), "allow")
        decision = policy.evaluate('grep -n "it\'s `perl`" README.md', self.CONFIG,
                                   agent="reviewer", project=None)
        self.assertEqual(decision.action, "deny")
        self.assertIn("perl is not an allowed command", decision.reason)
        self.assertEqual(self.decide("go test -run 'uses `perl`'"), "deny")

    def test_other_agents_decide_as_before(self):
        for agent in (None, "implementer"):
            for cmd in ("go test -run 'a|b'", "go test -run 'a|b' | tail -3"):
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.decide(cmd, agent=agent), "allow")


class ReviewerIntegrationGateTest(unittest.TestCase):
    """`integration_test_command` is not a gate a read-only agent runs by default: it is cited
    from CI or left to the maintainer, unless `review_commands` lists the same line (#1770).
    The three other gate keys and every other agent decide as before."""

    CONFIG = {"lint_command": "make lint", "test_command": "make test",
              "coverage_command": "make cov", "integration_test_command": "make it"}
    INTEGRATION = ["make it", "make it | tail -5", "  make it  ", "make it 2>&1 | head -n 20",
                   "time make it"]
    GATES = ["make lint", "make lint 2>&1 | tail -3", "make test", "make test | head -n 5",
             "make cov", "time make test"]

    def evaluate(self, command, agent="reviewer", **config):
        return policy.evaluate(command, dict(self.CONFIG, **config), agent=agent, project=None)

    def test_the_integration_gate_is_denied_naming_the_opt_in(self):
        for cmd in self.INTEGRATION:
            with self.subTest(cmd=cmd):
                decision = self.evaluate(cmd)
                self.assertEqual(decision.action, "deny")
                self.assertIn("integration gate", decision.reason)
                self.assertIn("review_commands", decision.reason)
                self.assertIn("CI", decision.reason)
                self.assertIn("template ADR 0016", decision.reason)
                self.assertFalse(policy.names_form(decision.reason))

    def test_it_is_allowed_when_review_commands_lists_the_same_line(self):
        for entries in (["make it"], ["go vet *", " make it "]):
            for cmd in self.INTEGRATION:
                with self.subTest(entries=entries, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, review_commands=entries).action, "allow")

    def test_another_entry_does_not_make_it_a_gate(self):
        # A prefix entry allows its plain line as any entry does, never the trimming pipe;
        # an entry for another line allows nothing here.
        self.assertEqual(self.evaluate("make it", review_commands=["make *"]).action, "allow")
        for entries in (["make *"], ["make it now"], ["make"], "make it", [["make it"]], [None]):
            with self.subTest(entries=entries):
                self.assertEqual(self.evaluate("make it | tail -5",
                                               review_commands=entries).action, "deny")
        for entries in (["make it now"], ["make"], "make it", [["make it"]], [None]):
            with self.subTest(entries=entries):
                self.assertEqual(self.evaluate("make it", review_commands=entries).action,
                                 "deny")

    def test_the_opt_in_allows_nothing_but_the_gate_line(self):
        for cmd in ("make it; id", "make it | sh", "make it > /tmp/x", "make it | tail -f",
                    "make it && make deploy", "make it $X", "make it\nid", "make item",
                    "make it | tail -5 | sh"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd, review_commands=["make it"]).action, "deny")

    def test_the_three_other_gates_are_unchanged(self):
        for entries in (None, [], ["make it"]):
            for cmd in self.GATES:
                with self.subTest(entries=entries, cmd=cmd):
                    config = {} if entries is None else {"review_commands": entries}
                    self.assertEqual(self.evaluate(cmd, **config).action, "allow")

    def test_a_line_that_is_also_another_gate_stays_a_gate(self):
        self.assertEqual(self.evaluate("make test", integration_test_command="make test").action,
                         "allow")

    def test_an_integration_line_the_allowlist_allows_is_judged_by_it(self):
        config = {"integration_test_command": "python3 -m unittest discover -s it"}
        self.assertEqual(self.evaluate("python3 -m unittest discover -s it", **config).action,
                         "allow")

    def test_an_empty_or_placeholder_value_names_no_gate(self):
        for value in ("", "  ", "{{INTEGRATION_TEST_COMMAND}}", None, 3):
            for cmd in ("make it", "{{INTEGRATION_TEST_COMMAND}}", ""):
                with self.subTest(value=value, cmd=cmd):
                    decision = self.evaluate(cmd, integration_test_command=value,
                                             review_commands=["{{INTEGRATION_TEST_COMMAND}}"])
                    self.assertNotIn("integration gate", decision.reason)
                    if cmd:
                        self.assertEqual(decision.action, "deny")

    def test_other_agents_run_it_as_before(self):
        for agent in (None, "implementer", "integrator"):
            for cmd in self.INTEGRATION + self.GATES:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent=agent).action, "allow")

    def test_it_follows_the_configured_read_only_agents(self):
        self.assertEqual(self.evaluate("make it", "auditor", read_only_agents=["auditor"]).action,
                         "deny")
        self.assertEqual(self.evaluate("make it", read_only_agents=["auditor"]).action, "allow")


class ReviewerPlainLineReasonTest(unittest.TestCase):
    """A read-only agent's denied line whose first command is a configured gate, a
    `review_commands` entry's line, or the test runner's line is told which plain line passes
    on a line of its own, so the next session or the Lead's brief can follow it (#1635,
    #1739). The decision stays deny and the reason names no stated form: the line is not
    re-run in the session the deny stopped."""

    CONFIG = {"lint_command": "make lint", "test_command": "make test",
              "coverage_command": "ruff check . && mypy .", "integration_test_command": "make it",
              "review_commands": ["go test *", "python3 scripts/pr_checks.py --local *"]}
    PIPE = "one trimming pipe"

    GATES = [
        ('make lint 2>&1 | tail -3; echo "lint exit ${PIPESTATUS[0]}"', "make lint"),
        ("make lint > /tmp/x", "make lint"),
        ("make lint 2>&1", "make lint"),
        ("make lint; echo $?", "make lint"),
        ("make lint && make test", "make lint"),
        ("make lint | tee /tmp/x", "make lint"),
        ("make lint | tail -3 | sh", "make lint"),
        ("make lint\necho done", "make lint"),
        ("  make lint 2>/dev/null", "make lint"),
        ("time make lint; echo $?", "make lint"),
        ("make test | grep -c FAIL", "make test"),
        ("ruff check . && mypy . ; echo $?", "ruff check . && mypy ."),
        ("ruff check . && mypy . | tee /tmp/x", "ruff check . && mypy ."),
    ]
    LINES = [
        ("go test ./... | tail -5", "go test ./..."),
        ("go test -run 'TestA|TestB' 2>&1 | tail -5", "go test -run 'TestA|TestB'"),
        ("go test ./... > /tmp/x", "go test ./..."),
        ("go test ./... 170>/tmp/x", "go test ./..."),  # a file descriptor, not an argument
        ("go test ./...; echo $?", "go test ./..."),
        ("go test ./... && make lint", "go test ./..."),
        ("python3 scripts/pr_checks.py --local dev | tail -3",
         "python3 scripts/pr_checks.py --local dev"),
        ("python3 scripts/run_tests.py -s tests --timeout 170 | tail -5",
         "python3 scripts/run_tests.py -s tests --timeout 170"),
        ("python3 scripts/run_tests.py -s tests --timeout 170 2>&1 | tail -5; echo $?",
         "python3 scripts/run_tests.py -s tests --timeout 170"),
        ("TEST_TIER=slow python3 scripts/run_tests.py -s tests | tail -5",
         "TEST_TIER=slow python3 scripts/run_tests.py -s tests"),
        ("python3 scripts/job_log.py 123 --tail 50 | grep -n FAIL",
         "python3 scripts/job_log.py 123 --tail 50"),
        ("python3 scripts/pr_wait.py 12 --timeout 170; echo $?",
         "python3 scripts/pr_wait.py 12 --timeout 170"),
    ]
    UNNAMED = [
        "make lint-fix | tail -3",
        "make lint FIX=1 | tail -3",
        "make linty; echo $?",
        "make lin | tail -3",
        "cd /tmp/x && make lint | tail -3 | sh",
        "echo start; make lint",
        "make it; echo $?",
        "go vet ./... | tail -5",
        'go test "$X" | tail -5',
        "go test $(id) | tail -5",
        "go test 'a | tail -5",
        "python3 scripts/run_tests.py | tail -5",
        "python3 scripts/run_tests.py -s tests --durations /tmp/d | tail -5",
        "python3 scripts/run_tests.py -s tests --timeout 170>/tmp/x",
        "python3 scripts/job_log.py 123 --follow | tail -5",
        "python3 scripts/other.py | tail -5",
        "sed -n 1,5p README.md | tail -3",
        "(make lint) | tail -3",
    ]

    def evaluate(self, command, agent="reviewer", **config):
        return policy.evaluate(command, dict(self.CONFIG, **config), agent=agent, project=None,
                               is_script=lambda path: True)

    def assert_named(self, command, line):
        decision = self.evaluate(command)
        self.assertEqual(decision.action, "deny")
        self.assertIn(f"`{line}`", decision.reason)
        self.assertIn("as a line of its own", decision.reason)
        self.assertIn("do not re-run this line or a part of it", decision.reason)
        self.assertIn("template ADR 0016", decision.reason)
        self.assertNotIn(policy.STATED_FORM_NOTE, decision.reason)
        self.assertFalse(policy.names_form(decision.reason))
        return decision.reason

    def test_a_denied_gate_line_names_the_gate_and_its_one_trimming_pipe(self):
        for command, line in self.GATES:
            with self.subTest(cmd=command):
                self.assertIn(self.PIPE, self.assert_named(command, line))

    def test_a_denied_entry_or_runner_line_names_the_plain_line_without_a_pipe(self):
        for command, line in self.LINES:
            with self.subTest(cmd=command):
                self.assertNotIn(self.PIPE, self.assert_named(command, line))

    def test_the_named_line_is_one_the_policy_allows(self):
        for command, line in self.GATES + self.LINES:
            with self.subTest(line=line):
                self.assertEqual(self.evaluate(line).action, "allow")

    def test_the_opted_in_integration_gate_is_named_as_a_gate(self):
        decision = self.evaluate("make it; echo $?", review_commands=["make it"])
        self.assertEqual(decision.action, "deny")
        self.assertIn("`make it`", decision.reason)
        self.assertIn(self.PIPE, decision.reason)

    def test_another_denied_line_names_no_plain_line(self):
        for command in self.UNNAMED:
            with self.subTest(cmd=command):
                decision = self.evaluate(command)
                self.assertEqual(decision.action, "deny")
                self.assertNotIn("as a line of its own", decision.reason)

    def test_a_write_after_the_gate_keeps_its_own_reason(self):
        for command in ("make lint; git push origin x", "make lint && gh pr merge 3"):
            with self.subTest(cmd=command):
                decision = self.evaluate(command)
                self.assertEqual(decision.action, "deny")
                self.assertIn("is read-only", decision.reason)
                self.assertNotIn("as a line of its own", decision.reason)

    def test_a_long_plain_line_is_not_quoted_in_the_reason(self):
        long = "go test " + " ".join(f"./pkg{number}" for number in range(60))
        decision = self.evaluate(long + " | tail -5")
        self.assertEqual(decision.action, "deny")
        self.assertNotIn("as a line of its own", decision.reason)

    def test_other_agents_are_not_denied(self):
        for agent in (None, "implementer"):
            for command, _ in self.GATES[:6] + self.LINES[:3]:
                with self.subTest(agent=agent, cmd=command):
                    self.assertNotEqual(self.evaluate(command, agent=agent).action, "deny")


class ReviewerJobLogTest(unittest.TestCase):
    """A read-only agent reads a CI job's log only through the bounded reader, as a whole
    line: `python3 scripts/job_log.py <job id>` with the options the helper documents
    (#1714). The raw reads (`gh run view --log`, the logs endpoints of `gh api`) are denied to
    it with a reason naming the helper. The lines are only classified, never run."""

    HELPER = "python3 scripts/job_log.py"

    ALLOWED = [
        "python3 scripts/job_log.py 123",
        "python3 scripts/job_log.py 127003854281",
        "python3 scripts/job_log.py " + "1" * 20,
        "  python3 scripts/job_log.py 123  ",
        "python3 scripts/job_log.py 123 --tail 50",
        "python3 scripts/job_log.py 123 --head 5",
        "python3 scripts/job_log.py 123 --tail 123456789",
        "python3 scripts/job_log.py 123 --grep FAIL",
        "python3 scripts/job_log.py 123 --grep 'FAILED test'",
        'python3 scripts/job_log.py 123 --grep "it\'s"',
        "python3 scripts/job_log.py 123 --grep FAIL --tail 50",
        "python3 scripts/job_log.py 123 --head 50 --grep FAIL",
        "time python3 scripts/job_log.py 123 --tail 5",
    ]

    DENIED = [
        # another option, or an option in another form
        "python3 scripts/job_log.py 123 --follow",
        "python3 scripts/job_log.py 123 --allow-escape-sequences",
        "python3 scripts/job_log.py 123 --help",
        "python3 scripts/job_log.py --help",
        "python3 scripts/job_log.py 123 -h",
        "python3 scripts/job_log.py 123 --tai 3",
        "python3 scripts/job_log.py 123 --tail=3",
        "python3 scripts/job_log.py 123 --grep=FAIL",
        "python3 scripts/job_log.py 123 -n 3",
        "python3 scripts/job_log.py 123 --tail 3 --head 3",
        "python3 scripts/job_log.py 123 --tail 3 --tail 4",
        "python3 scripts/job_log.py 123 --grep a --grep b",
        "python3 scripts/job_log.py 123 --tail x",
        "python3 scripts/job_log.py 123 --tail -1",
        "python3 scripts/job_log.py 123 --tail",
        "python3 scripts/job_log.py 123 --tail '3'",
        "python3 scripts/job_log.py 123 --tail 1234567890",
        "python3 scripts/job_log.py 123 --tail \u0663",
        "python3 scripts/job_log.py 123 --grep",
        "python3 scripts/job_log.py 123 --grep ''",
        "python3 scripts/job_log.py 123 --grep ' '",
        "python3 scripts/job_log.py 123 --grep -x",
        "python3 scripts/job_log.py 123 --grep '-x'",
        "python3 scripts/job_log.py 123 '--grep' x",
        "python3 scripts/job_log.py 123 extra",
        "python3 scripts/job_log.py --tail 3 123",
        "python3 scripts/job_log.py 123 --",
        # a job id that is not literal digits
        "python3 scripts/job_log.py",
        "python3 scripts/job_log.py 12a",
        "python3 scripts/job_log.py -1",
        "python3 scripts/job_log.py '123'",
        'python3 scripts/job_log.py "123"',
        "python3 scripts/job_log.py 1\\23",
        "python3 scripts/job_log.py " + "1" * 21,
        "python3 scripts/job_log.py \u0661\u0662",
        "python3 scripts/job_log.py 123 456",
        "python3 scripts/job_log.py {job}",
        "python3 scripts/job_log.py 1.5",
        # an expansion, a substitution, a glob, or a brace
        "python3 scripts/job_log.py $J",
        "python3 scripts/job_log.py ${J}",
        "python3 scripts/job_log.py $(id)",
        "python3 scripts/job_log.py `id`",
        'python3 scripts/job_log.py 123 --grep "$X"',
        "python3 scripts/job_log.py 123 --grep '$X'",
        "python3 scripts/job_log.py 123 --grep $'a'",
        'python3 scripts/job_log.py 123 --grep "$(id)"',
        "python3 scripts/job_log.py 123 --grep '`id`'",
        "python3 scripts/job_log.py 123 --grep 'a|b'",
        "python3 scripts/job_log.py 123 --grep 'a;b'",
        "python3 scripts/job_log.py 123 --grep a*",
        "python3 scripts/job_log.py 123 --grep ~",
        "python3 scripts/job_log.py 123 --grep ~root",
        "python3 scripts/job_log.py 123 --grep a\\ b",
        "python3 scripts/job_log.py 12{3,4}",
        "python3 scripts/job_log.py 12?",
        "python3 scripts/job_log.py 123 --tail $N",
        # another spelling of the path, or a path before the script
        "python3 ./scripts/job_log.py 123",
        "python3 /abs/scripts/job_log.py 123",
        "python3 scripts//job_log.py 123",
        "python3 scripts/../scripts/job_log.py 123",
        "python3 'scripts/job_log.py' 123",
        "python3 scripts/job_log.p[y] 123",
        "python3 scripts/Job_Log.py 123",
        "python3 scripts/job_log 123",
        "python3 other/scripts/job_log.py 123",
        "python3 x.py scripts/job_log.py 123",
        "scripts/job_log.py 123",
        "./scripts/job_log.py 123",
        # an option to python3, another interpreter, or a wrapper
        "python3 -m scripts.job_log 123",
        "python3 -m job_log 123",
        "python3 -I scripts/job_log.py 123",
        "python3 -u scripts/job_log.py 123",
        "python3 -c 'import job_log' 123",
        "python3 - scripts/job_log.py 123",
        "python scripts/job_log.py 123",
        "python3.12 scripts/job_log.py 123",
        "/usr/bin/python3 scripts/job_log.py 123",
        '"python3" scripts/job_log.py 123',
        "\\python3 scripts/job_log.py 123",
        "env python3 scripts/job_log.py 123",
        "timeout 5 python3 scripts/job_log.py 123",
        "command python3 scripts/job_log.py 123",
        "time -p python3 scripts/job_log.py 123",
        # an environment assignment before it
        "GH_TOKEN=x python3 scripts/job_log.py 123",
        "GH_HOST=example.com python3 scripts/job_log.py 123",
        "GH_REPO=o/r python3 scripts/job_log.py 123",
        "PATH=/tmp/bin python3 scripts/job_log.py 123",
        "PYTHONPATH=. python3 scripts/job_log.py 123",
        "TEST_TIER=slow python3 scripts/job_log.py 123",
        "X=1 python3 scripts/job_log.py 123",
        "env GH_TOKEN=x python3 scripts/job_log.py 123",
        # a second command, a pipe, or a redirection
        "python3 scripts/job_log.py 123; id",
        "python3 scripts/job_log.py 123 && id",
        "python3 scripts/job_log.py 123 || id",
        "python3 scripts/job_log.py 123 | tail -5",
        "python3 scripts/job_log.py 123 | head",
        "python3 scripts/job_log.py 123 | sh",
        "python3 scripts/job_log.py 123 > /tmp/x",
        "python3 scripts/job_log.py 123 >> /tmp/x",
        "python3 scripts/job_log.py 123 2>&1",
        "python3 scripts/job_log.py 123 2>/dev/null",
        "python3 scripts/job_log.py 123 < /tmp/x",
        "python3 scripts/job_log.py 123 <<< x",
        "python3 scripts/job_log.py 123 &",
        "python3 scripts/job_log.py 123\nid",
        "python3 scripts/job_log.py 123 \\\n--tail 5",
        "python3 scripts/job_log.py 123 # c",
        "(python3 scripts/job_log.py 123)",
        "{ python3 scripts/job_log.py 123; }",
        "cd /tmp/x && python3 scripts/job_log.py 123",
        "id; python3 scripts/job_log.py 123",
        "python3 scripts/job_log.py 123 <(id)",
    ]

    RAW = [
        "gh run view 123 --log",
        "gh run view --job 123 --log",
        "gh run view 123 --log-failed",
        "gh run view --log 123",
        "gh run view 123 --log=true",
        "gh run view 123 --log-failed=true",
        "gh run view -R o/r 123 --log",
        "gh -R o/r run view 123 --log",
        "gh run view 123 --log | tail -5",
        "gh run view 123 --log-failed | grep -n FAIL",
        "gh run view 123 --log > /tmp/x",
        "gh api repos/o/r/actions/jobs/123/logs",
        "gh api repos/{owner}/{repo}/actions/jobs/123/logs",
        "gh api /repos/o/r/actions/jobs/123/logs",
        "gh api https://api.github.com/repos/o/r/actions/jobs/123/logs",
        "gh api repos/o/r/actions/jobs/123/logs/",
        "gh api 'repos/o/r/actions/jobs/123/logs?x=1'",
        "gh api repos/o/r/actions/jobs/123/logs#x",
        "gh api repos/o/r/actions/runs/123/logs",
        "gh api repos/o/r/actions/runs/123/attempts/1/logs",
        "gh api --paginate repos/o/r/actions/jobs/123/logs",
        "gh api -H 'Accept: application/vnd.github+json' repos/o/r/actions/jobs/123/logs",
        "gh api --method GET repos/o/r/actions/jobs/123/logs",
        "gh api -X GET repos/o/r/actions/jobs/123/logs",
        "gh api REPOS/O/R/ACTIONS/JOBS/123/LOGS",
        "gh api repos/o/r/actions/jobs/123/log%73",
        "gh api repos/o/r/%61ctions/jobs/123/logs",
        "gh api repos/o/r/actions//jobs/123//logs",
        "gh api repos/o/r/actions/jobs/123/./logs",
        "gh api repos/o/r/actions/jobs/123/logs | head -50",
        # a glob or a brace the shell may expand into the endpoint
        "gh api repos/o/r/actions/jobs/123/log?",
        "gh api repos/o/r/actions/jobs/123/lo?s",
        "gh api repos/o/r/actions/jobs/123/log*",
        "gh api repos/o/r/actions/jobs/123/[l]ogs",
        "gh api repos/o/r/actions/jobs/123/{logs,x}",
        "gh api repos/o/r/actions/jobs/*/logs",
        # the form two Reviewers were denied: the decision stays, the reason names the helper
        "gh api --allow-escape-sequences repos/o/r/actions/jobs/123/logs",
    ]

    OTHER_READS = [
        "gh run view 123",
        "gh run view 123 --json jobs",
        "gh run view --job 123",
        "gh run view 123 --json jobs --jq '.jobs[] | select(.conclusion==\"failure\") | .name'",
        "gh run list --limit 5",
        "gh pr checks 12",
        "gh api repos/o/r/actions/runs/123/jobs",
        "gh api repos/o/r/actions/jobs/123",
        "gh api 'repos/o/r/actions/runs?per_page=5'",
        "gh api repos/o/r/actions/runs?per_page=5",
        "gh api 'repos/o/r/actions/runs/123/jobs?filter=latest&per_page=100'",
        "gh api repos/{owner}/{repo}/actions/runs/123",
        "gh api repos/o/r/contents/logs",
        "gh api repos/o/r/contents/docs/actions/logs",
        "gh run view --help",
    ]

    def evaluate(self, command, agent="reviewer", **config):
        return policy.evaluate(command, config, agent=agent, project=None)

    def test_the_helper_line_is_allowed_with_its_documented_options(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd).action, "allow")

    def test_every_near_miss_of_the_helper_line_is_denied(self):
        for cmd in self.DENIED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd).action, "deny")

    def test_a_review_commands_entry_is_not_needed_and_adds_no_near_miss(self):
        # The installer empties review_commands in a project: the form needs no entry. An
        # entry for another line allows no near miss of this one.
        for entries in ([], ["go test *"], ["python3 scripts/pr_checks.py --local *"]):
            for cmd in self.ALLOWED:
                with self.subTest(entries=entries, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, review_commands=entries).action, "allow")
            for cmd in self.DENIED:
                with self.subTest(entries=entries, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, review_commands=entries).action, "deny")

    def test_the_policy_and_the_helper_agree_on_the_bounds(self):
        # The policy keeps its own copies and never reads the script when it judges a line.
        helper = (Path(__file__).resolve().parents[3] / "scripts" / "job_log.py").read_text()
        self.assertIn(f'JOB_ID = re.compile(r"{policy._JOB_LOG_ID.pattern}")', helper)
        self.assertIn(f'COUNT = re.compile(r"{policy._JOB_LOG_COUNT.pattern}")', helper)
        for option in sorted(policy._JOB_LOG_COUNTS | policy._JOB_LOG_TEXTS):
            self.assertIn(f'add_argument("{option}"', helper)
        self.assertEqual(len(re.findall(r"add_argument\(", helper)),
                         1 + len(policy._JOB_LOG_COUNTS | policy._JOB_LOG_TEXTS))

    def test_a_raw_log_read_is_denied_naming_the_helper(self):
        for cmd in self.RAW:
            with self.subTest(cmd=cmd):
                decision = self.evaluate(cmd)
                self.assertEqual(decision.action, "deny")
                self.assertIn("python3 scripts/job_log.py <job id>", decision.reason)
                self.assertFalse(policy.names_form(decision.reason))

    def test_the_other_run_and_job_reads_are_allowed_as_before(self):
        for cmd in self.OTHER_READS:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.evaluate(cmd).action, "allow")

    def test_other_agents_read_a_raw_log_as_before(self):
        for agent in (None, "implementer", "integrator"):
            for cmd in self.RAW[:-1]:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.evaluate(cmd, agent=agent).action, "allow")

    def test_another_line_is_not_lexed_for_the_helper_form(self):
        lexed, lex = [], policy._lex

        def counted(text, *args, **kwargs):
            lexed.append(text)
            return lex(text, *args, **kwargs)

        with mock.patch.object(policy, "_lex", counted):
            self.assertFalse(policy._job_log("git status --short"))
            self.assertFalse(policy._job_log("python3 scripts/pr_wait.py 12"))
            self.assertEqual(lexed, [])
            self.assertTrue(policy._job_log("python3 scripts/job_log.py 123"))
            self.assertNotEqual(lexed, [])


class ReviewerHiddenBodyFormTest(unittest.TestCase):
    """#1800 (ticket 104.4 AC4): a `--body` that holds a variable or a substitution is denied
    to a read-only agent with the `--body-file` stated form, as it is to a write role, and the
    substitution inside `--body` is no other command of the line for any agent. Any other
    objection on the line still drops the note. Each line is only classified, never run."""

    FORM = "--body-file <literal absolute path>"
    COMPOUND = "This line holds other commands"

    VARIABLE = [
        'gh pr comment 1807 --body "$V"',
        "gh pr comment 1807 --body $V",
        'gh pr comment 1807 --body="$V"',
        'gh pr comment 1807 -b "$V"',
        'gh pr comment 1807 --body "${V}"',
        'gh pr comment 1807 --body "Findings: $V"',
        'gh pr review 1807 --comment --body "$V"',
        'gh pr review 1807 --comment -b "$V"',
        'gh pr comment 1807 -R o/r --body "$V"',
    ]

    SUBSTITUTION = [
        'gh pr comment 1807 --body "$(cat /tmp/review.md)"',
        "gh pr comment 1807 --body $(cat /tmp/review.md)",
        'gh pr comment 1807 --body="$(cat /tmp/review.md)"',
        'gh pr comment 1807 --body "`cat /tmp/review.md`"',
        'gh pr comment 1807 --body "$(cat /tmp/a.md; cat /tmp/b.md)"',
        'gh pr review 1807 --comment --body "$(cat /tmp/review.md)"',
    ]

    # Another objection stands on each line, so no form is named to a read-only agent.
    OTHER_OBJECTION = [
        # another word of the gh command expands
        'gh pr comment "$N" --body "$V"',
        'gh pr comment $(echo 1807) --body "$(cat /tmp/review.md)"',
        'gh pr comment 1807 --repo "$R" --body "$V"',
        'gh pr comment 1807 --body "$V" --body-file "$F"',
        # the substitution runs what the allowlist denies
        'gh pr comment 1807 --body "$(rm -rf src)"',
        'gh pr comment 1807 --body "$(python3 scripts/build.py)"',
        'gh pr comment 1807 --body "$(cat /tmp/a.md > notes.md)"',
        'gh pr comment 1807 --body "$(git push origin HEAD)"',
        # another command, a redirection, an assignment or a wrapper on the line
        'gh pr comment 1807 --body "$V"; git status',
        'git status && gh pr comment 1807 --body "$(cat /tmp/review.md)"',
        'gh pr comment 1807 --body "$V" > notes.md',
        'gh pr comment 1807 --body "$V" > /tmp/out.txt',
        'V=x gh pr comment 1807 --body "$V"',
        'V=$(cat /tmp/review.md) gh pr comment 1807 --body "$V"',
        'bash -c \'gh pr comment 1807 --body "$V"\'',
        'gh pr comment 1807 --body "$V" &',
        'gh pr comment 1807 --body "$((1 + 1))"',
        'gh pr comment 1807 --body "${V:=x}"',
        'gh pr comment 1807 --body <(cat /tmp/review.md)',
        # a gh command a read-only agent never runs
        'gh pr edit 1807 --body "$V"',
        'gh pr review 1807 --approve --body "$V"',
        'gh issue comment 12 --body "$V"',
        'gh pr create --title t --body "$V"',
    ]

    def evaluate(self, command, agent="reviewer", **config):
        return policy.evaluate(command, config, agent=agent, project=None,
                               read_file=lambda path: None)

    def test_a_variable_or_a_substitution_in_the_body_names_the_stated_form(self):
        for cmd in self.VARIABLE + self.SUBSTITUTION:
            with self.subTest(cmd=cmd):
                decision = self.evaluate(cmd)
                self.assertEqual(decision.action, "deny")
                self.assertIn("cannot read the text this gh command posts", decision.reason)
                self.assertIn(self.FORM, decision.reason)
                self.assertTrue(decision.reason.endswith(policy.STATED_FORM_NOTE),
                                decision.reason)

    def test_the_substitution_inside_the_body_is_no_other_command_for_any_agent(self):
        for agent in ("reviewer", "implementer", "integrator", None):
            for cmd in self.SUBSTITUTION:
                with self.subTest(agent=agent, cmd=cmd):
                    reason = self.evaluate(cmd, agent=agent).reason
                    self.assertTrue(policy.names_form(reason), reason)
                    self.assertNotIn(self.COMPOUND, reason)

    def test_another_objection_on_the_line_names_no_form(self):
        for cmd in self.OTHER_OBJECTION:
            with self.subTest(cmd=cmd):
                decision = self.evaluate(cmd)
                self.assertEqual(decision.action, "deny")
                self.assertFalse(policy.names_form(decision.reason), decision.reason)
                self.assertNotIn(self.COMPOUND, decision.reason)

    def test_a_line_that_holds_another_command_keeps_the_compound_sentence(self):
        # For a write role, whose line passes but for the hidden body: the substitution
        # inside --body is no part of its own, every other command of the line still is.
        for cmd in ('gh pr comment 1807 --body "$(cat /tmp/review.md)"; git status',
                    'git status && gh pr comment 1807 --body "$V"',
                    'gh pr comment $(echo 1807) --body "$(cat /tmp/review.md)"',
                    'gh pr comment 1807 --repo "$(cat /tmp/r)" --body "$(cat /tmp/review.md)"',
                    'gh pr comment 1807 --body "$(cat /tmp/review.md)" < /tmp/x',
                    'bash -c \'gh pr comment 1807 --body "$(cat /tmp/review.md)"\''):
            with self.subTest(cmd=cmd):
                reason = self.evaluate(cmd, agent="implementer").reason
                self.assertTrue(policy.names_form(reason), reason)
                self.assertIn(self.COMPOUND, reason)

    def test_a_single_command_with_a_variable_never_had_the_sentence(self):
        for agent in ("reviewer", "implementer"):
            for cmd in self.VARIABLE:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertNotIn(self.COMPOUND, self.evaluate(cmd, agent=agent).reason)

    def test_the_stated_form_itself_is_judged_as_before(self):
        # The form's own line: allowed once the policy reads the file, for either role.
        for agent in ("reviewer", "implementer"):
            with self.subTest(agent=agent):
                decision = policy.evaluate(
                    "gh pr comment 1807 --body-file /tmp/review.md", {}, agent=agent,
                    project=None, read_file=lambda path: "Findings: none.\n")
                self.assertEqual(decision.action, "allow")

    def test_a_write_role_the_main_session_and_a_literal_body_decide_as_before(self):
        for agent in (None, "implementer", "integrator"):
            for cmd in self.VARIABLE + self.SUBSTITUTION:
                with self.subTest(agent=agent, cmd=cmd):
                    decision = self.evaluate(cmd, agent=agent)
                    self.assertEqual(decision.action, "deny")
                    self.assertTrue(policy.names_form(decision.reason))
        for agent in ("reviewer", "implementer"):
            with self.subTest(agent=agent):
                self.assertEqual(self.evaluate("gh pr comment 1807 --body 'Findings: none.'",
                                               agent=agent).action, "allow")

    def test_it_follows_the_configured_read_only_agents(self):
        cmd = 'gh pr comment 1807 --body "$(cat /tmp/review.md)"'
        for agents in (["reviewer"], ["auditor"], ["reviewer", "auditor"]):
            with self.subTest(agents=agents):
                reason = self.evaluate(cmd, agent="auditor", read_only_agents=agents).reason
                self.assertTrue(policy.names_form(reason), reason)
                self.assertNotIn(self.COMPOUND, reason)


if __name__ == "__main__":
    unittest.main()
