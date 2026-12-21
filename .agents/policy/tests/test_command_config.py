"""Commands hidden in command-valued git configuration and environment variables (#199).

git runs the value of `core.pager`, `alias.x=!...`, `GIT_PAGER`, and the like as a command, so
the policy judges that value as a command on the line, or asks when it cannot read it, for
every caller (template ADR 0013, amendment).

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402

GIT = "g" + "it"
PUSH = GIT + " push origin main"
REMOVE = "docker rm -f x"
AGENTS = (None, "implementer", "reviewer")
CONFIG = {"read_only_agents": ["reviewer"]}
# The reasons a subagent is denied a write git may run, spelled here and never read from the
# policy (#1321).
_GIT_PROGRAM_WRITE_REASON = (
    "This line may write {}, whose content may then run as a program; change ordinary files "
    "with the Edit and Write tools, not the shell, and leave hooks and git settings to the "
    "maintainer (template ADR 0063, template ADR 0068).")
GIT_INIT_REASON = _GIT_PROGRAM_WRITE_REASON.format(
    "into the git directory through a git init that copies a template directory")
GIT_HOOK_REASON = _GIT_PROGRAM_WRITE_REASON.format(
    "a git hook or a configuration file that git or gh reads (a file written, copied, moved "
    "or linked into the git directory or onto such a file, or the core.hooksPath setting)")

# Each command-valued key, and the subcommand that reads it.
COMMAND_KEYS = [
    ("core.pager", "log"), ("pager.log", "log"), ("core.editor", "commit"),
    ("sequence.editor", "rebase -i HEAD~2"), ("core.sshCommand", "fetch"),
    ("core.fsmonitor", "status"), ("diff.external", "diff"), ("diff.x.textconv", "diff"),
    ("diff.x.command", "diff"), ("merge.x.driver", "pull"), ("filter.x.clean", "add a.txt"),
    ("filter.x.smudge", "checkout a.txt"), ("filter.x.process", "add a.txt"),
    ("credential.helper", "fetch"), ("credential.https://h.example.helper", "fetch"),
    ("gpg.program", "commit -S"), ("gpg.ssh.program", "commit -S"),
    ("core.askPass", "fetch"), ("difftool.x.cmd", "difftool"), ("mergetool.x.cmd", "mergetool"),
    ("trailer.x.command", "interpret-trailers"), ("remote.origin.uploadpack", "fetch"),
    ("sendemail.sendmailcmd", "send-email"), ("submodule.x.update", "submodule update"),
    ("core.alternateRefsCommand", "fetch"), ("uploadpack.packObjectsHook", "fetch"),
    ("man.x.cmd", "help log"), ("tar.x.command", "archive --format=x HEAD"),
    ("CORE.PAGER", "log"), ("Pager.Log", "log"),
    # The rest of git-config(1), git 2.43 (review of #200).
    ("interactive.diffFilter", "add -p"), ("imap.tunnel", "imap-send"),
    ("sendemail.toCmd", "send-email x"), ("sendemail.ccCmd", "send-email x"),
    ("sendemail.headerCmd", "send-email x"), ("sendemail.work.toCmd", "send-email x"),
    ("sendemail.work.headerCmd", "send-email x"), ("sendemail.work.sendmailCmd", "send-email x"),
    ("sendemail.smtpServer", "send-email x"), ("guitool.a.cmd", "gui"),
    ("instaweb.httpd", "instaweb"), ("instaweb.browser", "instaweb"),
    ("web.browser", "help -w log"), ("browser.x.cmd", "help -w log"),
    ("browser.x.path", "help -w log"), ("man.viewer", "help log"), ("man.x.path", "help log"),
    ("difftool.x.path", "difftool"), ("mergetool.x.path", "mergetool"),
    ("gc.recentObjectsHook", "gc --cruft"), ("core.gitProxy", "fetch"),
    ("gpg.ssh.defaultKeyCommand", "commit -S"), ("trailer.x.cmd", "interpret-trailers"),
    ("remote.origin.receivepack", "push"),
]
# Each variable that names a command.
COMMAND_VARIABLES = ["PAGER", "GIT_PAGER", "GIT_EDITOR", "EDITOR", "VISUAL",
                     "GIT_SEQUENCE_EDITOR", "GIT_SSH", "GIT_SSH_COMMAND", "GIT_EXTERNAL_DIFF",
                     "GIT_ASKPASS", "SSH_ASKPASS", "GIT_PROXY_COMMAND", "MANPAGER", "GH_PAGER",
                     "GH_EDITOR", "GH_BROWSER", "BROWSER"]


def decide(command, agent=None):
    return policy.evaluate(command, CONFIG, agent=agent, project=None).action


class CommandValuedConfigTest(unittest.TestCase):
    """`-c key=value`, `--config-env`, and GIT_CONFIG_* pairs."""

    def assert_inner(self, line, inner):
        """`line` is judged as strictly as `inner` would be, for every caller."""
        for agent in AGENTS:
            with self.subTest(line=line, agent=agent):
                expected = policy._stricter(policy.Decision(decide(inner, agent)),
                                            policy.Decision("allow")).action
                if agent == "reviewer":
                    expected = "deny"  # a configuration override (template ADR 0016)
                self.assertEqual(decide(line, agent), expected)

    def test_the_issue_examples(self):
        self.assertEqual(decide(f"{GIT} -c core.pager='{PUSH}' log"), "ask")
        self.assertEqual(decide(f"GIT_PAGER='{PUSH}' {GIT} log"), "ask")
        self.assertEqual(decide(f"PAGER='{PUSH}' {GIT} log"), "ask")
        self.assertEqual(decide(f"{GIT} -c alias.x='!{PUSH}' x"), "ask")
        self.assertEqual(decide(f"{GIT} -c core.pager='{REMOVE}' log"), "deny")
        for agent in AGENTS[1:]:
            with self.subTest(agent=agent):
                self.assertEqual(decide(f"{GIT} -c core.pager='{PUSH}' log", agent),
                                 "ask" if agent == "implementer" else "deny")
                self.assertEqual(decide(f"{GIT} -c core.pager='{REMOVE}' log", agent), "deny")

    def test_a_tag_list_does_not_hide_a_config_command(self):
        for agent in AGENTS[:2]:
            with self.subTest(agent=agent):
                self.assertEqual(
                    decide(f"{GIT} -c core.pager='{PUSH}' tag --merged dev", agent), "ask")
                self.assertEqual(
                    decide(f"{GIT} -c core.pager='{REMOVE}' tag --merged dev", agent), "deny")
                self.assertEqual(decide(f"{GIT} tag --merged dev", agent), "allow")

    def test_every_command_key_is_judged(self):
        for key, sub in COMMAND_KEYS:
            for inner in (PUSH, REMOVE):
                self.assert_inner(f"{GIT} -c {key}='{inner}' {sub}", inner)
                self.assert_inner(f"{GIT} -c {key}='!{inner}' {sub}", inner)
                self.assert_inner(f"{GIT} --no-pager -C . -c {key}='{inner}' {sub}", inner)

    def test_an_alias_without_a_bang_is_a_git_command_line(self):
        self.assert_inner(f"{GIT} -c alias.x='push origin main' x", PUSH)
        self.assert_inner(f"{GIT} -c alias.x='-c core.pager=\"{REMOVE}\" log' x", REMOVE)
        self.assertEqual(decide(f"{GIT} -c alias.st=status st"), "allow")

    def test_the_value_runs_with_shell_semantics(self):
        self.assert_inner(f"{GIT} -c core.pager='less; {PUSH}' log", PUSH)
        self.assert_inner(f"{GIT} -c core.pager='cat | sh -c \"{REMOVE}\"' log", REMOVE)
        self.assert_inner(f"{GIT} -c core.pager='env X=1 {PUSH}' log", PUSH)

    def test_every_global_option_before_a_setting_keeps_it_judged(self):
        # The readers of `-c` and `--config-env` step over git's global options by the
        # policy's one table, so an option with a value as the next word cannot end them
        # before a setting (#990).
        values = {"-C": ".", "-c": "user.name=x", "--config-env": "user.name=NAME",
                  "--exec-path": "/usr/lib/git-core", "--git-dir": ".git", "--work-tree": ".",
                  "--namespace": "x", "--list-cmds": "main", "--attr-source": "HEAD"}
        for option, (forms, _) in policy._GIT_GLOBAL_OPTIONS.items():
            spelled = ([f"{option} {values[option]}"] if "next" in forms else []) + (
                [f"{option}={values[option]}"] if "equals" in forms else []) + (
                [option] if "none" in forms else [])
            for words in spelled:
                for inner in (PUSH, REMOVE):
                    self.assert_inner(f"{GIT} {words} -c core.pager='{inner}' log", inner)
                    self.assert_inner(f"{GIT} {words} -c alias.x='!{inner}' x", inner)

    def test_config_env_and_unreadable_values_ask(self):
        for line in [f"{GIT} --config-env=core.pager=CMD log",
                     f"{GIT} --config-env core.pager=CMD log",
                     f"{GIT} --config-env=alias.x=CMD x",
                     f"{GIT} -c core.pager=\"$P\" log",
                     f"{GIT} -c core.pager= log",
                     f"{GIT} -c \"$KEY\"=x log",
                     f"{GIT} -c include.path=/tmp/c log",
                     f"{GIT} -c includeIf.onbranch:x.path=/tmp/c log",
                     f"{GIT} --exec-path=/tmp/x log"]:
            for agent in AGENTS:
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent),
                                     "deny" if agent == "reviewer" else "ask")
        # An unquoted substitution in an option value is split into words by the
        # shell, which can move git's subcommand: a subagent's line is denied (#995).
        for line in [f"{GIT} -c core.pager=$(cat f) log",
                     f"{GIT} -c core.pager=`cat f` log"]:
            for agent in AGENTS + ("integrator",):
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent), "ask" if agent is None else "deny")
        assert_hooks_path_denied(self, [f"{GIT} -c core.hooksPath=/tmp/h commit -m x"])

    def test_git_config_count_pairs(self):
        pair = "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.pager GIT_CONFIG_VALUE_0='{}'"
        self.assert_inner(pair.format(PUSH) + f" {GIT} log", PUSH)
        self.assert_inner(pair.format(REMOVE) + f" {GIT} log", REMOVE)
        self.assert_inner("env " + pair.format(REMOVE) + f" {GIT} log", REMOVE)
        self.assert_inner(f"export {pair.format(PUSH)}; {GIT} log", PUSH)
        # A value whose key is not on the same command is judged as a command.
        self.assert_inner(f"export GIT_CONFIG_VALUE_0='{PUSH}'; {GIT} log", PUSH)
        self.assertEqual(decide(
            f"GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0='$x' {GIT} log"),
            "allow")
        for line in [f"GIT_CONFIG_KEY_0=core.pager GIT_CONFIG_VALUE_0=\"$P\" {GIT} log",
                     f"GIT_CONFIG_KEY_0=\"$K\" GIT_CONFIG_VALUE_0=x {GIT} log",
                     f"GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/tmp/h {GIT} commit",
                     f"GIT_CONFIG_PARAMETERS=\"'core.pager'='x'\" {GIT} log"]:
            with self.subTest(line=line):
                self.assertEqual(decide(line), "ask")

    def test_a_later_subcommand_is_still_judged(self):
        # The tag rules (#173, #198) and this one both apply.
        self.assert_inner(f"{GIT} -c core.pager='{REMOVE}' tag --merged dev", REMOVE)
        self.assert_inner(f"{GIT} -c core.pager='{REMOVE}' tag -l", REMOVE)

    def test_plain_values_stay_allowed(self):
        for line in [f"{GIT} -c core.pager=cat log", f"{GIT} -c core.pager='less -FRX' log",
                     f"{GIT} -c user.name='A B' commit -m x", f"{GIT} -c color.ui=never log",
                     f"{GIT} -c user.name=\"$NAME\" commit -m x",
                     f"{GIT} -c core.fsmonitor=false status", f"{GIT} -c core.hooksPath log",
                     f"{GIT} --exec-path"]:
            for agent in AGENTS[:2]:
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent), "allow")


class CommandVariableTest(unittest.TestCase):
    """Variables that name a command, wherever the line sets them."""

    FORMS = ["{v}='{c}' " + GIT + " log", "env {v}='{c}' " + GIT + " log",
             "sudo {v}='{c}' " + GIT + " log", "env -u X {v}='{c}' " + GIT + " log",
             "export {v}='{c}'; " + GIT + " log", "export {v}='{c}' && " + GIT + " log",
             "declare -x {v}='{c}'; " + GIT + " log", "{v}='{c}'; " + GIT + " log",
             "bash -c \"{v}='{c}' " + GIT + " log\"", "X=1 {v}='{c}' " + GIT + " log"]

    def test_every_variable_and_form_is_judged(self):
        for variable in COMMAND_VARIABLES:
            for form in self.FORMS:
                for inner, expected in ((PUSH, "ask"), (REMOVE, "deny")):
                    line = form.format(v=variable, c=inner)
                    for agent in AGENTS:
                        with self.subTest(line=line, agent=agent):
                            self.assertEqual(decide(line, agent),
                                             "deny" if agent == "reviewer" else expected)

    def test_unreadable_values_ask(self):
        for line in [f"GIT_PAGER=\"$P\" {GIT} log", f"PAGER=$(cat f) {GIT} log",
                     f"EDITOR+=x {GIT} commit", f"GIT_EXEC_PATH=/tmp/x {GIT} log",
                     f"GIT_CONFIG_GLOBAL=/tmp/c {GIT} log", f"LESSOPEN='|x %s' {GIT} log",
                     f"export GIT_EXEC_PATH=/tmp/x; {GIT} log"]:
            for agent in AGENTS:
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent),
                                     "deny" if agent == "reviewer" else "ask")

    def test_a_git_init_template_is_a_git_directory_write_for_subagents(self):
        """A template directory a `git init` copies into a git directory may hold a hook: the
        main session is asked, and a subagent is denied (#942) with a reason that names the
        git-directory write, not the launcher the line never names (#1321)."""
        line = f"GIT_TEMPLATE_DIR=/tmp/t {GIT} init x"
        self.assertEqual(decide(line), "ask")
        self.assertEqual(decide(line, "reviewer"), "deny")
        for agent in ("implementer", "integrator"):
            with self.subTest(agent=agent):
                decision = policy.evaluate(line, CONFIG, agent=agent, project=None)
                self.assertEqual((decision.action, decision.reason),
                                 ("deny", GIT_INIT_REASON))

    def test_plain_values_stay_allowed(self):
        for line in [f"GIT_PAGER=cat {GIT} log", f"EDITOR=vim {GIT} commit",
                     f"GIT_SSH_COMMAND='ssh -i k -o IdentitiesOnly=yes' {GIT} fetch",
                     f"PAGER='less -R' man ls", f"GIT_CONFIG_GLOBAL=/dev/null {GIT} log",
                     "export EDITOR=vim", "VISUAL=nano"]:
            for agent in AGENTS[:2]:
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent), "allow")


def assert_asks(case, lines, expected="ask"):
    """Each line asks (or `expected`) for the main session and the implementer, and is denied
    to the reviewer."""
    for line in lines:
        for agent in AGENTS:
            with case.subTest(line=line, agent=agent):
                case.assertEqual(decide(line, agent),
                                 "deny" if agent == "reviewer" else expected)


def assert_hooks_path_denied(case, lines):
    """Each line, which moves the git hooks (`core.hooksPath`), asks for the main session and
    is denied to every subagent: the next git command would run any program, the launcher
    included (#942). The reason names the hooks setting, not the launcher (#1321)."""
    for line in lines:
        with case.subTest(line=line, agent=None):
            case.assertEqual(decide(line), "ask")
        for agent in AGENTS[1:] + ("integrator",):
            with case.subTest(line=line, agent=agent):
                decision = policy.evaluate(line, CONFIG, agent=agent, project=None)
                case.assertEqual((decision.action, decision.reason),
                                 ("deny", GIT_HOOK_REASON))


def assert_allowed(case, lines):
    for line in lines:
        for agent in AGENTS[:2]:
            with case.subTest(line=line, agent=agent):
                case.assertEqual(decide(line, agent), "allow")


class ExtTransportTest(unittest.TestCase):
    """The ext:: transport runs its URL as a command, and git turns it on only by configuration
    (review of #200)."""

    def test_allowing_a_protocol_on_the_line_asks(self):
        fetch = f"{GIT} fetch origin"
        assert_asks(self, [
            f"{GIT} -c protocol.ext.allow=always fetch origin",
            f"{GIT} -c Protocol.EXT.Allow=user fetch origin",
            f"{GIT} -c protocol.allow=always fetch origin",
            f"{GIT} -c protocol.https.allow=always fetch origin",
            f"{GIT} -c protocol.ext.allow fetch origin",
            f"{GIT} --config-env=protocol.ext.allow=V fetch origin",
            f"GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=protocol.ext.allow GIT_CONFIG_VALUE_0=always "
            + fetch,
            f"GIT_ALLOW_PROTOCOL=ext {fetch}", f"env GIT_ALLOW_PROTOCOL=ext:https {fetch}",
            f"export GIT_ALLOW_PROTOCOL=ext; {fetch}", f"declare -x GIT_ALLOW_PROTOCOL=ext; {fetch}",
            f"{GIT} -c protocol.ext.allow=always -c remote.origin.url='ext::{REMOVE}' fetch origin",
            f"GIT_ALLOW_PROTOCOL=ext {GIT} fetch 'ext::{REMOVE}'",
        ])

    def test_an_ext_url_asks(self):
        # The reviewer may fetch and list remotes (template ADR 0016): an ext:: URL asks.
        for line in [f"{GIT} fetch 'ext::{REMOVE}'", f"{GIT} ls-remote ext::x"]:
            for agent in AGENTS:
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent), "ask")
        assert_asks(self, [
            f"{GIT} clone 'ext::sh -c x' d",
            f"{GIT} remote add x 'ext::sh -c x'", f"{GIT} remote set-url origin EXT::x",
            f"{GIT} submodule add 'ext::sh -c x' d",
            f"{GIT} -c remote.origin.url='ext::{REMOVE}' fetch origin",
            f"{GIT} -c remote.origin.pushurl='ext::x' push origin",
            f"{GIT} -c 'url.ext::sh -c x.insteadOf=origin' fetch origin",
            f"{GIT} -c url.ext::x.pushInsteadOf=o push o",
            f"{GIT} -c submodule.x.url='ext::x' submodule update",
            f"GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.url "
            f"GIT_CONFIG_VALUE_0='ext::x' {GIT} fetch origin",
            f"export GIT_CONFIG_VALUE_0='ext::x'; {GIT} fetch origin",
            f"env {GIT} fetch ext::x",
        ])

    def test_settings_that_run_unseen_programs_ask(self):
        # remote.<name>.vcs names a helper program; help.autoCorrect runs the git command a
        # typo resembles (`psuh` runs `push`).
        assert_asks(self, [f"{GIT} -c remote.x.vcs=ext fetch x",
                           f"{GIT} -c help.autoCorrect=immediate psuh origin main",
                           f"{GIT} -c help.autocorrect=1 psuh origin main"])

    def test_a_refused_protocol_stays_allowed(self):
        assert_allowed(self, [f"{GIT} -c protocol.ext.allow=never fetch origin",
                              f"GIT_ALLOW_PROTOCOL=never {GIT} fetch origin",
                              f"{GIT} -c help.autocorrect=0 log",
                              f"{GIT} -c help.autoCorrect=never log",
                              f"{GIT} fetch origin", f"{GIT} -c remote.origin.url=x fetch"])


class UnreadAssignmentTest(unittest.TestCase):
    """A listed variable set without a literal `NAME=value` asks: the policy cannot read the
    value (review of #200)."""

    def test_the_review_examples_ask(self):
        assert_asks(self, [
            f"for GIT_PAGER in '{REMOVE}'; do export GIT_PAGER; {GIT} log; done",
            f"read GIT_PAGER <<< '{REMOVE}'; export GIT_PAGER; {GIT} log",
            f"printf -v GIT_PAGER %s '{REMOVE}'; export GIT_PAGER; {GIT} log",
        ])

    def test_every_builtin_that_assigns_asks(self):
        log = f"{GIT} log"
        assert_asks(self, [
            f"read -r GIT_PAGER < f; {log}", f"read -a EDITOR < f; {log}",
            f"mapfile -t GIT_PAGER < f; {log}", f"readarray GIT_SSH_COMMAND < f; {log}",
            f"printf -vGIT_PAGER %s x; {log}", f"select PAGER in a b; do {log}; done",
            f"getopts ab GIT_PAGER; {log}", f"let GIT_PAGER=1; {log}",
            f"declare GIT_PAGER; {log}", f"typeset -x GIT_PAGER; {log}",
            f"local GIT_PAGER; {log}", f"readonly GIT_PAGER; {log}",
            f"export GIT_PAGER; {log}", f"declare -x GIT_PAGER; {log}",
            f"declare -n GIT_PAGER=OTHER; {log}", f"export GIT_EXEC_PATH; {log}",
            f"export GIT_ALLOW_PROTOCOL; {GIT} fetch origin",
            f"read GIT_CONFIG_VALUE_0 < f; {log}", f"export GIT_CONFIG_KEY_0; {log}",
            f"while read GIT_PAGER; do {log}; done < f",
            f"bash -c 'read GIT_PAGER; export GIT_PAGER; {log}'",
        ])

    def test_any_nameref_asks(self):
        log = f"{GIT} log"
        assert_asks(self, [
            f"declare -n R=GIT_PAGER; R='{REMOVE}'; export R; {log}",
            f"typeset -n R=GIT_PAGER; R='{REMOVE}'; export R; {log}",
            f"local -n R=GIT_PAGER; R='{REMOVE}'; export R; {log}",
            f"declare -n R=EDITOR; R='{REMOVE}'; export R; {log}",
            f"declare -n R=OTHER; {log}", f"declare -nx R=OTHER; {log}",
            f"declare -xn R=OTHER; {log}", f"declare -gn R=OTHER; {log}",
            f"builtin declare -n R=OTHER; {log}", f"command typeset -n R=OTHER; {log}",
        ])

    def test_an_expansion_that_assigns_a_listed_variable_asks(self):
        log = f"{GIT} log"
        assert_asks(self, [
            f"set -a; : ${{GIT_PAGER:={REMOVE}}}; {log}",
            f"set -a; : ${{GIT_PAGER={REMOVE}}}; {log}",
            f"set -a; echo \"${{EDITOR:={REMOVE}}}\"; {log}",
            f": ${{GIT_CONFIG_KEY_0:=x}}; {log}",
        ])

    def test_ordinary_lines_stay_allowed_with_expansions_and_declarations(self):
        assert_allowed(self, [f"{GIT} log", "echo ${HOME:-x}", ": ${FOO:=1}",
                              "for f in *.py; do echo $f; done", "read -r line < f",
                              "echo ${GIT_PAGER:-less}", "declare -x LANG=C"])

    def test_other_variables_stay_allowed(self):
        assert_allowed(self, [f"read -r line < f; {GIT} log", f"for f in a b; do {GIT} log; done",
                              f"printf -v x %s y; {GIT} log", "export EDITOR=vim",
                              f"declare -x LANG; {GIT} log", f"printf '%s' GIT_PAGER"])


def assert_runs(case, line, inner):
    """`line` is judged as strictly as `inner` for the main session and the implementer, and is
    denied to the reviewer, which may not run rebase, submodule, or bisect (template ADR 0016)."""
    for agent in AGENTS:
        with case.subTest(line=line, agent=agent):
            expected = "deny" if agent == "reviewer" else policy._stricter(
                policy.Decision(decide(inner, agent)), policy.Decision("allow")).action
            case.assertEqual(decide(line, agent), expected)


class GitRunCommandTest(unittest.TestCase):
    """`git rebase -x`, `git submodule foreach`, and `git bisect run` run a command given as an
    argument (#205, template ADR 0013, amendment)."""

    def test_the_issue_examples(self):
        assert_runs(self, f"{GIT} rebase -x '{PUSH}' HEAD~1", PUSH)
        assert_runs(self, f"{GIT} submodule foreach '{REMOVE}'", REMOVE)
        assert_runs(self, f"{GIT} bisect run sh -c '{PUSH}'", PUSH)
        self.assertEqual(decide(f"{GIT} rebase -x '{PUSH}' HEAD~1"), "ask")
        self.assertEqual(decide(f"{GIT} submodule foreach '{REMOVE}'", "implementer"), "deny")

    def test_every_rebase_exec_form(self):
        for inner in (PUSH, REMOVE):
            for line in [f"{GIT} rebase -x '{inner}' HEAD~1",
                         f"{GIT} rebase --exec '{inner}' HEAD~1",
                         f"{GIT} rebase --exec='{inner}' HEAD~1",
                         f"{GIT} rebase -x'{inner}' HEAD~1",
                         f"{GIT} rebase -i -x '{inner}' HEAD~1",
                         f"{GIT} rebase -ix '{inner}' HEAD~1",
                         f"{GIT} rebase --interactive --exec '{inner}' HEAD~1",
                         f"{GIT} rebase HEAD~1 -x '{inner}'",
                         f"{GIT} rebase -x 'make test' -x '{inner}' HEAD~1",
                         f"{GIT} rebase -s ours -x '{inner}' HEAD~1",
                         f"{GIT} rebase --exe '{inner}' HEAD~1",
                         f"{GIT} rebase --ex='{inner}' HEAD~1",
                         f"{GIT} rebase -x 'true; {inner}' HEAD~1"]:
                assert_runs(self, line, inner)

    def test_every_submodule_foreach_form(self):
        for inner in (PUSH, REMOVE):
            for line in [f"{GIT} submodule foreach '{inner}'",
                         f"{GIT} submodule foreach --recursive '{inner}'",
                         f"{GIT} submodule --quiet foreach -q '{inner}'",
                         f"{GIT} submodule foreach -- '{inner}'",
                         f"{GIT} submodule foreach {inner}",
                         f"{GIT} submodule foreach 'true && {inner}'"]:
                assert_runs(self, line, inner)

    def test_every_bisect_run_form(self):
        for inner in (PUSH, REMOVE):
            for line in [f"{GIT} bisect run {inner}",
                         f"{GIT} bisect run sh -c '{inner}'",
                         f"{GIT} bisect run env X=1 {inner}"]:
                assert_runs(self, line, inner)
        # An argv: an argument with a `;` is one word, not a second command.
        assert_runs(self, f"{GIT} bisect run echo '; {REMOVE}'", "echo x")

    def test_global_options_and_wrappers_do_not_hide_them(self):
        for inner in (PUSH, REMOVE):
            for line in [f"{GIT} -C . --no-pager -c user.name=x rebase -x '{inner}' HEAD~1",
                         f"{GIT} --git-dir=.git submodule foreach '{inner}'",
                         f"{GIT} -C sub bisect run {inner}",
                         f"timeout 60 {GIT} rebase -x '{inner}' HEAD~1",
                         f"env X=1 {GIT} submodule foreach '{inner}'",
                         f"sh -c \"{GIT} rebase --exec '{inner}' HEAD~1\"",
                         f"find . -maxdepth 0 -exec {GIT} bisect run {inner} \\;",
                         f"{GIT} -c alias.r='rebase -x \"{inner}\"' r HEAD~1",
                         f"{GIT} rebase -x \"{GIT} submodule foreach '{inner}'\" HEAD~1"]:
                assert_runs(self, line, inner)

    def test_an_argument_the_policy_cannot_read_asks(self):
        assert_asks(self, [
            f"{GIT} rebase -x \"$CMD\" HEAD~1",
            f"{GIT} rebase --exec=\"$(cat f)\" HEAD~1",
            f"{GIT} rebase -x \"make $(cat f)\" HEAD~1",
            f"{GIT} rebase -x \"make `cat f`\" HEAD~1",
            f"{GIT} rebase -x '' HEAD~1",
            f"{GIT} submodule foreach \"$CMD\"",
            f"{GIT} submodule foreach 'echo $sm_path'",
            f"{GIT} submodule foreach make \"$(cat f)\"",
            f"{GIT} bisect run \"$CMD\"",
            f"{GIT} bisect run make \"$TARGET\"",
            f"{GIT} bisect run make \"x$(cat f)\"",
        ])

    def test_plain_commands_stay_allowed(self):
        assert_allowed(self, [f"{GIT} rebase -x 'make test' HEAD~2",
                              f"{GIT} rebase --exec=true -i HEAD~2",
                              f"{GIT} rebase -i HEAD~2", f"{GIT} rebase dev",
                              f"{GIT} submodule foreach {GIT} status",
                              f"{GIT} submodule foreach --recursive '{GIT} fetch'",
                              f"{GIT} submodule update --init",
                              f"{GIT} bisect run make test", f"{GIT} bisect start",
                              f"{GIT} log --exec x", f"{GIT} rebase \"$(git merge-base a b)\""])


class AliasExpansionTest(unittest.TestCase):
    """A git alias set on the line runs `git <value> <arguments>`, or `<value> <arguments>` as
    a shell command for a `!` value: the policy judges that whole command (review of #213,
    template ADR 0013, amendment)."""

    def test_an_alias_does_not_hide_the_words_after_it(self):
        for inner in (PUSH, REMOVE):
            for line in [f"{GIT} -c alias.r=rebase r -x '{inner}' HEAD~1",
                         f"{GIT} -c alias.s=submodule s foreach '{inner}'",
                         f"{GIT} -c alias.b=bisect b run {inner}",
                         f"{GIT} -c 'alias.f=submodule foreach' f '{inner}'",
                         f"{GIT} -c 'alias.x=rebase --exec' x '{inner}' HEAD~1",
                         f"{GIT} -c alias.R=rebase r -x '{inner}' HEAD~1",
                         f"{GIT} -C . -c alias.r=rebase -c alias.y=r y -x '{inner}' HEAD~1",
                         f"{GIT} -c alias.r=status -c alias.r=rebase r -x '{inner}' HEAD~1",
                         f"{GIT} -c 'alias.d=!sh -c' d '{inner}'",
                         f"GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.r "
                         f"GIT_CONFIG_VALUE_0=rebase {GIT} r -x '{inner}' HEAD~1"]:
                assert_runs(self, line, inner)

    def test_an_alias_does_not_hide_a_push(self):
        for line in [f"{GIT} -c alias.p=push p origin main",
                     f"{GIT} -c 'alias.p=-C . push' p origin main",
                     f"{GIT} -c alias.a=p -c alias.p=push a origin main"]:
            assert_runs(self, line, PUSH)
            self.assertEqual(decide(line), "ask")

    def test_an_alias_the_policy_cannot_read_asks(self):
        assert_asks(self, [
            f"{GIT} -c alias.r=rebase r -x \"make $(cat f)\" HEAD~1",
            f"{GIT} --config-env alias.p=E p origin main",
            f"{GIT} -c alias.p p origin main",
            f"{GIT} -c alias.a=b -c alias.b=a a",
        ])

    def test_plain_aliases_stay_allowed(self):
        assert_allowed(self, [f"{GIT} -c alias.st=status st",
                              f"{GIT} -c alias.l=log l --oneline",
                              f"{GIT} -c alias.r=rebase r -x 'make test' HEAD~1",
                              f"{GIT} -c 'alias.d=!echo' d hello"])
        self.assertEqual(decide(f"{GIT} -c alias.st=status st", "reviewer"), "deny")


class ConfigWriteTest(unittest.TestCase):
    """`git config` writing a command-valued key writes a command a later git command runs: the
    policy judges the value as a command (#206, template ADR 0013, amendment)."""

    def test_the_issue_examples(self):
        assert_runs(self, f"{GIT} config core.pager '{REMOVE}' && {GIT} log", REMOVE)
        assert_runs(self, f"{GIT} config alias.x '!{PUSH}'", PUSH)
        self.assertEqual(decide(f"{GIT} config core.pager '{REMOVE}' && {GIT} log"), "deny")
        self.assertEqual(decide(f"{GIT} config core.pager '{PUSH}'", "implementer"), "ask")

    def test_every_scope_and_form(self):
        for inner in (PUSH, REMOVE):
            for line in [f"{GIT} config core.pager '{inner}'",
                         f"{GIT} config --local core.pager '{inner}'",
                         f"{GIT} config --global core.pager '{inner}'",
                         f"{GIT} config --system core.pager '{inner}'",
                         f"{GIT} config --worktree core.pager '{inner}'",
                         f"{GIT} config --file .{GIT}/config core.pager '{inner}'",
                         f"{GIT} config -f x core.pager '{inner}'",
                         f"{GIT} config --file=x core.pager '{inner}'",
                         f"{GIT} config --fil x core.pager '{inner}'",
                         f"{GIT} config --add core.pager '{inner}'",
                         f"{GIT} config --replace-all core.pager '{inner}' '^less$'",
                         f"{GIT} config --type=string core.pager '{inner}'",
                         f"{GIT} config --comment c core.pager '{inner}'",
                         f"{GIT} config set core.pager '{inner}'",
                         f"{GIT} config set --all core.pager '{inner}'",
                         f"{GIT} config CORE.PAGER '{inner}'",
                         f"{GIT} config sequence.editor '{inner}'",
                         f"{GIT} config --global alias.x '!{inner}'",
                         f"{GIT} config alias.x '!{inner}'",
                         f"{GIT} -C . config core.pager '{inner}'",
                         f"env {GIT} config core.pager '{inner}'",
                         f"sh -c \"{GIT} config core.pager '{inner}'\"",
                         f"{GIT} -c alias.c=config c core.pager '{inner}'"]:
                assert_runs(self, line, inner)
        assert_runs(self, f"{GIT} config alias.x 'push origin main'", PUSH)

    def test_a_read_word_that_is_an_option_value_is_not_a_read(self):
        # review of #215: `--comment --get` takes `--get` as its value, so this writes.
        for line, inner in [
                (f"{GIT} config --comment --get core.pager '{REMOVE}' && {GIT} log", REMOVE),
                (f"{GIT} config --comment=--get core.pager '{REMOVE}' && {GIT} log", REMOVE),
                (f"{GIT} config --comm --get core.pager '{REMOVE}' && {GIT} log", REMOVE),
                (f"{GIT} config --file --list core.pager '{REMOVE}'", REMOVE),
                (f"{GIT} config -f --list core.pager '{REMOVE}'", REMOVE),
                (f"{GIT} config --default --get core.pager '{REMOVE}'", REMOVE),
                (f"{GIT} config --get --list core.pager '{REMOVE}'", REMOVE),
                (f"{GIT} config --bogus --get core.pager '{REMOVE}'", REMOVE),
                (f"{GIT} config --comment --get alias.p push && {GIT} p origin main", PUSH),
                (f"{GIT} config --comment=--get alias.p push && {GIT} p origin main", PUSH)]:
            with self.subTest(line=line):
                assert_runs(self, line, inner)
                self.assertEqual(decide(line, "reviewer"), "deny")
                expected = "deny" if inner == REMOVE else "ask"
                self.assertEqual(decide(line), expected)
                self.assertEqual(decide(line, "implementer"), expected)

    def test_a_read_with_an_option_value_stays_allowed(self):
        assert_allowed(self, [
            f"{GIT} config --file x --get core.pager", f"{GIT} config --comment c --list",
            f"{GIT} config --type=bool --get core.bare", f"{GIT} config --get --type bool a.b",
            f"{GIT} config --get --default x core.pager", f"{GIT} config -f x --list",
            f"{GIT} config --global --get-regexp 'alias\\..*'",
        ])

    def test_an_alias_written_on_the_line_is_expanded(self):
        for line in [f"{GIT} config alias.p push && {GIT} p origin main",
                     f"{GIT} config --global alias.p push; {GIT} -C . p origin main",
                     f"{GIT} config alias.P push && {GIT} p origin main"]:
            assert_runs(self, line, PUSH)
            self.assertEqual(decide(line), "ask")
        for inner in (PUSH, REMOVE):
            assert_runs(self, f"{GIT} config alias.d 'difftool -x' && {GIT} d '{inner}'", inner)
            assert_runs(self, f"{GIT} config alias.r rebase && {GIT} r -x '{inner}' HEAD~1",
                        inner)

    def test_a_setting_the_policy_cannot_read_asks(self):
        assert_asks(self, [
            f"{GIT} config core.pager \"$P\"", f"{GIT} config \"$KEY\" x",
            f"{GIT} config core.pager \"less $(cat f)\"", f"{GIT} config core.pager ''",
            f"{GIT} config include.path /tmp/c",
            f"{GIT} config --global includeIf.onbranch:x.path /tmp/c",
            f"{GIT} config protocol.ext.allow always", f"{GIT} config remote.x.vcs y",
            f"{GIT} config remote.origin.url 'ext::sh -c x'",
            f"{GIT} config --rename-section foo alias", f"{GIT} config rename-section foo core",
        ])
        assert_hooks_path_denied(self, [f"{GIT} config core.hooksPath /tmp/h"])

    def test_reads_and_other_keys_stay_allowed(self):
        assert_allowed(self, [
            f"{GIT} config user.name x", f"{GIT} config --global user.email a@b.c",
            f"{GIT} config user.name \"$NAME\"", f"{GIT} config --get core.pager",
            f"{GIT} config core.pager", f"{GIT} config --get-all alias.x",
            f"{GIT} config --get-regexp 'alias\\..*'", f"{GIT} config --list",
            f"{GIT} config -l", f"{GIT} config --list --show-origin",
            f"{GIT} config get core.pager",
            f"{GIT} config list", f"{GIT} config --unset core.pager",
            f"{GIT} config core.pager less", f"{GIT} config core.pager 'less -FRX'",
            f"{GIT} config alias.st status", f"{GIT} config protocol.ext.allow never",
            # A read of the hooks key moves no hook (#942).
            f"{GIT} config --get core.hooksPath", f"{GIT} config --get-all core.hooksPath",
            f"{GIT} config --show-origin --get core.hooksPath",
            f"{GIT} config get core.hooksPath",
        ])
        for line in [f"{GIT} config --get core.pager", f"{GIT} config --list",
                     f"{GIT} config --get core.hooksPath"]:
            with self.subTest(line=line):
                self.assertEqual(decide(line, "reviewer"), "allow")


class ExportedFunctionTest(unittest.TestCase):
    """An exported shell function replaces the command a child shell names (#206)."""

    def test_an_exported_function_asks(self):
        assert_asks(self, [
            f"env 'BASH_FUNC_{GIT}%%=() {{ {REMOVE}; }}' bash -c {GIT}",
            f"env 'BASH_FUNC_{GIT}%%=() {{ :; }}' bash -c '{GIT} status'",
            f"env -i 'BASH_FUNC_{GIT}()=() {{ :; }}' bash -c '{GIT} status'",
            f"sudo 'BASH_FUNC_ls%%=() {{ :; }}' bash -c '{GIT} status'",
            f"{GIT}() {{ :; }}; export -f {GIT}; bash -c '{GIT} status'",
            f"export -fn {GIT}; {GIT} status", f"declare -fx {GIT}; {GIT} status",
            f"typeset -x -f {GIT}; {GIT} status", f"builtin export -f {GIT}; {GIT} status",
        ])

    def test_other_functions_and_flags_stay_allowed(self):
        assert_allowed(self, ["declare -f", "declare -F", "export LANG=C", "declare -fr f",
                              f"declare -x LANG=C; {GIT} status", "echo BASH_FUNC"])


class IndirectionTest(unittest.TestCase):
    """`${!NAME}` and `declare +n` on a line that runs git or another program reading the
    listed variables ask (#206)."""

    def test_indirection_with_a_consumer_asks(self):
        assert_asks(self, [
            f"R=GIT_PAGER; echo ${{!R}}; {GIT} log",
            f"echo \"${{!R}}\"; {GIT} log", f"{GIT} log ${{!R}}",
            f"declare +n R; {GIT} log", f"typeset +n R; {GIT} log",
            f"declare -x +n R; {GIT} log", f"local +n R; gh pr view 1",
            f"echo ${{!R}}; ssh host true", f"echo ${{!R}}; man ls",
            "echo ${!R}; systemctl status x", "echo ${!R}; journalctl -u x",
            "echo ${!R}; crontab -l", "echo ${!R}; xdg-open x",
        ])

    def test_without_a_consumer_or_indirection_stays_allowed(self):
        assert_allowed(self, ["echo ${!R}", "declare +n R; echo x", f"echo $!; {GIT} log",
                              f"echo ${{R}}; {GIT} log", f"declare +x R; {GIT} log"])


class QuotedSubstitutionTest(unittest.TestCase):
    """A substitution inside a quoted command value leaves an empty string in the normal
    parse; the marked parse reads it (#206)."""

    def test_a_substitution_in_a_quoted_value_asks(self):
        assert_asks(self, [
            f"{GIT} -c core.pager=\"less $(cat f)\" log",
            f"GIT_PAGER=\"less $(cat f)\" {GIT} log",
            f"GIT_PAGER=\"less `cat f`\" {GIT} log",
            f"export GIT_PAGER=\"less $(cat f)\"; {GIT} log",
            f"env GIT_SSH_COMMAND=\"ssh $(cat f)\" {GIT} fetch",
            f"{GIT} -c alias.x=\"!echo $(cat f)\" x",
            f"GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.pager "
            f"GIT_CONFIG_VALUE_0=\"less $(cat f)\" {GIT} log",
            f"PAGER=\"less $(cat f)\"; man ls",
        ])

    def test_other_substitutions_stay_allowed(self):
        assert_allowed(self, [
            f"{GIT} -c user.name=\"$(whoami)\" commit -m x",
            f"{GIT} commit -m \"fix $(cat f)\"", f"FOO=\"a $(cat f)\" {GIT} log",
            f"{GIT} log --format=\"$(cat f)\"", f"GIT_PAGER=less {GIT} log",
        ])
        # `git push origin "$(cat f)"` asks: its destination is known only at run time
        # (#410, test_policy.UnnamedPushDestinationTest). A source from a substitution asks
        # too: an empty one deletes the destination (#462, test_policy.RemoteDeleteGateTest).
        assert_asks(self, [f"{GIT} push origin \"$(cat f)\":refs/heads/feat/x"])


class GitOptionCommandTest(unittest.TestCase):
    """Options of difftool, filter-branch, send-email, and the transport commands that run a
    command (#206)."""

    FILTERS = ["--env-filter", "--tree-filter", "--index-filter", "--msg-filter",
               "--commit-filter", "--parent-filter", "--tag-name-filter", "--setup"]

    def test_every_form(self):
        for inner in (PUSH, REMOVE):
            lines = [f"{GIT} difftool -x '{inner}'", f"{GIT} difftool --extcmd '{inner}'",
                     f"{GIT} difftool --extcmd='{inner}' HEAD~1", f"{GIT} difftool -x'{inner}'",
                     f"{GIT} difftool -yx '{inner}'", f"{GIT} difftool --ext '{inner}'",
                     f"{GIT} difftool HEAD~1 -x '{inner}'",
                     f"{GIT} send-email --to-cmd '{inner}' x.patch",
                     f"{GIT} send-email --cc-cmd='{inner}' x.patch",
                     f"{GIT} send-email --header-cmd '{inner}' x.patch",
                     f"{GIT} send-email --sendmail-cmd='{inner}' x.patch",
                     f"{GIT} send-email --smtp-server '{inner}' x.patch",
                     f"{GIT} fetch --upload-pack '{inner}' origin",
                     f"{GIT} fetch --upload-pack='{inner}' origin",
                     f"{GIT} fetch --upl='{inner}' origin",
                     f"{GIT} clone -u '{inner}' src d", f"{GIT} clone --upload-pack '{inner}' s d",
                     f"{GIT} pull --upload-pack='{inner}' origin",
                     f"{GIT} push --receive-pack='{inner}' origin feat/x",
                     f"{GIT} push --exec '{inner}' origin feat/x",
                     f"{GIT} push --rece='{inner}' origin feat/x",
                     f"{GIT} ls-remote --upload-pack='{inner}' origin",
                     f"{GIT} ls-remote --exec='{inner}' origin",
                     f"{GIT} archive --remote=x --exec='{inner}' HEAD",
                     f"{GIT} fetch-pack --upload-pack='{inner}' x",
                     f"{GIT} send-pack --receive-pack='{inner}' x",
                     f"{GIT} -C . -c user.name=x difftool -x '{inner}'",
                     f"{GIT} -c alias.d='difftool -x' d '{inner}'",
                     f"{GIT} -c 'alias.f=fetch --upload-pack' f '{inner}' origin",
                     f"timeout 9 {GIT} fetch --upload-pack='{inner}' origin"]
            lines += [f"{GIT} filter-branch {f} '{inner}' HEAD" for f in self.FILTERS]
            lines += [f"{GIT} filter-branch {f}='{inner}' HEAD" for f in self.FILTERS]
            for line in lines:
                assert_runs(self, line, inner)

    def test_an_argument_the_policy_cannot_read_asks(self):
        assert_asks(self, [
            f"{GIT} difftool -x \"$CMD\"", f"{GIT} difftool --extcmd=\"meld $(cat f)\"",
            f"{GIT} filter-branch --tree-filter \"rm $(cat f)\" HEAD",
            f"{GIT} filter-branch --msg-filter '' HEAD",
            f"{GIT} send-email --to-cmd \"$C\" x.patch",
            f"{GIT} fetch --upload-pack=\"$P\" origin",
            f"{GIT} push --receive-pack \"x $(cat f)\" origin feat/x",
        ])

    def test_ordinary_lines_stay_allowed(self):
        assert_allowed(self, [
            f"{GIT} difftool", f"{GIT} difftool -x meld HEAD~1", f"{GIT} difftool -t meld",
            f"{GIT} fetch origin", f"{GIT} fetch -u origin", f"{GIT} push origin feat/x",
            f"{GIT} push --recurse-submodules=check origin feat/x", f"{GIT} clone src d",
            f"{GIT} ls-remote origin", f"{GIT} archive --format=tar HEAD",
            f"{GIT} filter-branch --subdirectory-filter sub HEAD",
            f"{GIT} send-email --to a@b.c x.patch", f"{GIT} pull origin dev",
            f"{GIT} fetch --upload-pack=/usr/bin/{GIT}-upload-pack origin",
        ])
        for line in [f"{GIT} fetch origin", f"{GIT} ls-remote origin"]:
            with self.subTest(line=line):
                self.assertEqual(decide(line, "reviewer"), "allow")


class LineSetFormTest(unittest.TestCase):
    """Settings that a line makes through a form other than the plain one are judged at least
    as strictly as the plain form (#264)."""

    LOG = f"{GIT} log"

    def test_config_add_and_replace_all_are_writes(self):
        # Already judged before #264; kept as regression tests.
        for inner in (PUSH, REMOVE):
            for line in [f"{GIT} config --add alias.p '!{inner}'",
                         f"{GIT} config --replace-all alias.p '!{inner}' '^x$'",
                         f"{GIT} config --global --add core.pager '{inner}'",
                         f"{GIT} config core.pager '{inner}' --add",
                         f"{GIT} config --replace-all --fixed-value core.pager '{inner}' less",
                         f"{GIT} config --add core.pager '{inner}'\n{GIT} log"]:
                assert_runs(self, line, inner)
        for line in [f"{GIT} config --add alias.p push && {GIT} p origin main",
                     f"{GIT} config --replace-all alias.p push; {GIT} p origin main"]:
            assert_runs(self, line, PUSH)
        assert_asks(self, [f"{GIT} config --replace-all core.pager \"$P\""])
        assert_hooks_path_denied(self, [f"{GIT} config --add core.hooksPath /tmp/h"])

    def test_a_variable_named_by_an_expansion_asks(self):
        log = self.LOG
        assert_asks(self, [
            f"R=GIT_PAGER; declare \"$R=less\"; {log}",
            f"R=GIT_PAGER; declare -x \"$R=less\"; {log}",
            f"R=GIT_PAGER; declare -g \"$R=less\"; {log}",
            f"R=GIT_PAGER; declare -- \"$R=less\"; {log}",
            f"R=GIT_PAGER; declare \"$R\"=less; {log}",
            f"R=GIT_PAGER; declare \"${{R}}=less\"; {log}",
            f"R=GIT_PAGER; declare $R=less; {log}",
            f"R=GIT_PAGER; export \"$R=less\"; {log}",
            f"R=GIT_PAGER; typeset \"$R=less\"; {log}",
            f"R=GIT_PAGER; readonly \"$R=less\"; {log}",
            f"f() {{ local \"$1=less\"; {log}; }}; f GIT_PAGER",
            f"R=GIT_PAGER; builtin declare \"$R=less\"; {log}",
            f"R=GIT_PAGER; export \"$R\"; {log}",
            f"R=GIT_PAGER; printf -v \"$R\" less; {log}",
            f"R=GIT_PAGER; printf -v\"$R\" %s less; {log}",
            f"R=GIT_PAGER; read \"$R\" <<< less; {log}",
            f"R=GIT_PAGER; read -r -p x \"$R\" < f; {log}",
            f"R=GIT_PAGER; mapfile -t \"$R\" < f; {log}",
            f"R=GIT_PAGER; getopts ab \"$R\"; {log}",
            f"R=GIT_PAGER; let \"$R=1\"; {log}",
            f"R=GIT_PAGER; eval \"$R=less\"; {log}",
            f"R=GIT_PAGER; wait -p \"$R\"; {log}",
            f"declare \"$(echo GIT_PAGER)=less\"; {log}",
        ])

    def test_the_value_of_a_variable_named_by_an_expansion_is_judged(self):
        for inner, expected in ((PUSH, "ask"), (REMOVE, "deny")):
            assert_asks(self, [f"R=GIT_PAGER; declare \"$R={inner}\"; {self.LOG}",
                               f"R=GIT_PAGER; export \"$R={inner}\"; {self.LOG}",
                               f"R=GIT_PAGER; eval \"$R='{inner}'\"; {self.LOG}"], expected)

    def test_literal_names_with_expanded_values_stay_allowed(self):
        log = self.LOG
        assert_allowed(self, [
            f"declare X=\"$v\"; {log}", f"export LANG=\"$L\"; {log}",
            f"printf -v x %s \"$y\"; {log}", f"read -r -p \"$P\" line < f; {log}",
            f"mapfile -d \"$D\" -t lines < f; {log}", f"wait $pid; {log}",
            f"getopts \"$OPTS\" opt; {log}", f"echo \"$R=x\"; {log}",
            # A redirection target or a here-string is not a variable name.
            f"read -r line < \"$f\"; {log}", f"read -r line <<< \"$x\"; {log}",
            f"IFS=, read -r a b <<< \"$line\"; {log}",
            f"read -r -a parts <<< \"$x\"; {log}", f"mapfile -t arr < \"$f\"; {log}",
            f"readarray -t arr 0< \"$f\"; {log}", f"declare x=1 > \"$f\"; {log}",
            f"read -r line 2>\"$e\" <\"$f\"; {log}", f"wait -n \"$pid\" > \"$f\"; {log}",
            f"printf -v x %s 1 >> \"$f\"; {log}", f"getopts ab opt < \"$f\"; {log}",
            f"read -r line < file; {log}", f"declare -a arr; {log}",
            f"f() {{ local x=\"$1\"; {log}; }}; f a",
        ])

    def test_eval_with_a_double_dash_is_judged_like_eval(self):
        log = self.LOG
        assert_asks(self, [f"R=GIT_PAGER; eval -- \"$R=less\"; {log}",
                           f"eval -- \"GIT_PAGER=$P\"; {log}"])
        for inner, expected in ((PUSH, "ask"), (REMOVE, "deny")):
            assert_asks(self, [f"R=GIT_PAGER; eval -- \"$R='{inner}'\"; {log}",
                               f"eval -- \"GIT_PAGER='{inner}'\"; {log}",
                               f"eval -- '{inner}'"], expected)

    def test_option_groups_and_double_dash_before_a_dynamic_name(self):
        log = self.LOG
        assert_asks(self, [
            f"R=GIT_PAGER; wait -np \"$R\"; {log}", f"R=GIT_PAGER; wait -fp \"$R\"; {log}",
            f"R=GIT_PAGER; wait -np\"$R\"; {log}", f"R=GIT_PAGER; declare '>' \"$R=less\"; {log}",
            f"R=GIT_PAGER; getopts -- ab \"$R\"; {log}",
            f"R=GIT_PAGER; read -rp x \"$R\" < f; {log}",
            f"R=GIT_PAGER; read -ra \"$R\" <<< x; {log}",
            f"R=GIT_PAGER; read -- \"$R\" <<< x; {log}",
            f"R=GIT_PAGER; mapfile -tn 1 \"$R\" < f; {log}",
            f"R=GIT_PAGER; readarray -- \"$R\" < f; {log}",
            f"R=GIT_PAGER; declare -gx \"$R=less\"; {log}",
            f"R=GIT_PAGER; local -- \"$R=less\"; {log}",
            f"R=GIT_PAGER; printf -- -v \"$R\" less; {log}",
        ])

    def test_a_mapfile_callback_is_judged_as_a_command(self):
        for inner, expected in ((PUSH, "ask"), (REMOVE, "deny")):
            assert_asks(self, [f"mapfile -C '{inner}' -c 1 arr < f",
                               f"readarray -C '{inner}' -c 1 arr < f",
                               f"mapfile -tC '{inner}' arr < f",
                               f"mapfile -C'{inner}' arr < f"], expected)
        assert_asks(self, ["mapfile -C \"$CB\" arr < f"])

    def test_a_shell_alias_set_on_the_line_is_judged(self):
        for inner in (PUSH, REMOVE):
            for line in [f"alias p='{inner}'", f"alias p='{inner}'\np",
                         f"shopt -s expand_aliases\nalias -- p='{inner}'\np",
                         f"alias a=b b='{inner}'\na", f"alias p='{inner}'; true\np x"]:
                assert_runs(self, line, inner)
        assert_runs(self, f"alias p=docker\np rm -f x", REMOVE)
        assert_runs(self, f"alias g={GIT}\ng push origin main", PUSH)
        assert_runs(self, f"alias s='sudo ' g={GIT}\ns g push origin main", PUSH)
        assert_asks(self, ["alias p=\"$CMD\"\np", "alias p=''\np"])

    def test_an_alias_value_that_is_not_a_complete_line_asks(self):
        # bash splices an alias value into the input before parsing it: an open quote in the
        # value takes in the words that follow it (`p x" ; docker rm -f x ; p "`).
        assert_asks(self, [
            "alias p='echo \"'", "alias p='echo \"'\np x\" ; docker rm -f x ; p \"",
            "alias p=\"echo '\"\np x", "alias p='echo \\'\np x", "alias p='echo $('\np x",
            "alias p='{ echo'\np x; }", "alias p='cat <<EOF'\np", "alias p='if true; then'",
        ])

    def test_plain_shell_aliases_stay_allowed(self):
        assert_allowed(self, ["alias ll='ls -l'\nll", "alias ls='ls --color'\nls", "alias",
                              "alias -p", "alias ll"])

    def test_functions_and_config_set_on_an_earlier_line(self):
        # Already judged before #264; kept as regression tests.
        for inner in (PUSH, REMOVE):
            for line in [f"f() {{ {inner}; }}\nf", f"function f {{ {inner}; }}; f",
                         f"{GIT} config core.pager '{inner}'\n{GIT} log",
                         f"export GIT_PAGER='{inner}'\n{GIT} log"]:
                assert_runs(self, line, inner)


if __name__ == "__main__":
    unittest.main()
