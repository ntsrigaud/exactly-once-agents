"""Runtime-neutral command policy for the agent orchestration template.

Pure functions only: no hook I/O, no runtime payload formats. Each runtime adapter
(adapter_claude.py, adapter_agy.py) translates its hook payload into a command string,
calls evaluate(), and translates the Decision into that runtime's documented contract.

Decision actions:
  allow -- the policy has no objection; the runtime's native permission settings decide.
  ask   -- human-in-the-loop gate; the user must confirm.
  deny  -- blocked.

Projects extend it in .agents/policy/project_policy.py (template ADR 0009), which the
installer never creates or overwrites: `RULES` adds deny or ask rules, and
`exempt(rule_id, segment, config)` exempts a command from one of the EXEMPTABLE infrastructure
rules. The human-in-the-loop gates and the repository rules cannot be exempted. The segment
leaves out the program's global options (`docker -H x`, `git -C z`): a rule's `globals` field
matches them, an `exempt` that declares a `globals` parameter receives them, and one that does
not is not called for a command that carries any (#1626).

An adapter that knows which agent runs the command passes it as `agent`. Agents listed in
config["read_only_agents"] (default: the reviewer) may run only the command lines of the
read-only allowlist, which judges every command they run, and post comments; this can only add
a denial (template ADRs 0013 and 0016).
config["review_commands"] names the project's further commands they may run, each judged as
a gate command is (template ADR 0016, #231), and `python3 scripts/pr_wait.py <pr>` is the one
wait for a PR's checks they may run, as a whole line (#299), as is
`python3 scripts/release_notes.py <version>` with `--ref`, `--repo`, and `--title` (#446, #465). An entry may
name a repository script, `python3 scripts/<name>.py`, which runs only when the adapter's
`is_script` reports a regular file of the checkout (template ADR 0021, #298); so does an entry whose command word
is a path, and no entry naming a template script that writes, pushes, or merges allows a line
(template ADR 0023, #330, #331). Only agents in
config["review_agents"] post a `REVIEW-VERDICT` (template ADR 0014), and every agent stays
denied a `MAINTAINER-VERDICT` line, which no longer counts (template ADR 0063); the adapter
supplies `read_file` so the policy sees `--body-file` text.
One parser (_posts) reads the exact text a `gh` command posts, and a post whose text it cannot
read is denied to every caller (#150).

See .agents/decisions/0004-runtime-adapter-layering.md.
"""
import ast
import builtins
import collections.abc
import functools
import importlib.util
import inspect
import itertools
import json
import operator
import os
import posixpath
import re
import shlex
import threading
from dataclasses import dataclass
from pathlib import Path

CONFIG_FILE = Path(__file__).resolve().parent.parent / "config.json"
PROJECT_POLICY_FILE = Path(__file__).resolve().parent / "project_policy.py"

_PRECEDENCE = {"allow": 0, "ask": 1, "deny": 2}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
_WRAPPERS = {"sudo", "doas", "env", "command", "builtin", "nohup", "time", "timeout", "exec",
             "nice", "xargs"}


@dataclass(frozen=True)
class _Wrapper:
    """A program that runs the rest of its words as a command (#162, template ADR 0013).

    `letters` and `longs` are its options that take a value, from the rest of the word or the
    next word (`-o0`, `-o 0`, `--output=L`, `--output L`); `optional` ones take the next word
    only when it is a number (`nsenter -S 0`). `operands` is how many words come between the
    options and the command (`chroot <root>`, `taskset <mask>`), or "number" for one operand
    that is there only when it is a number (`chrt [<priority>]`). With one of `no_command`, the
    rest names processes, not a command. With `shell`, no command runs the user's shell, which
    reads the command's standard input. `attached` letters take a value only from the rest of
    their word (getopt's `x::`, `xargs -i[R]`).

    `flags` and `long_flags` are its options that take no value; a long option whose value is
    optional (`--eof[=E]`) is one of them, since getopt_long gives it a value only after `=`.
    An exact long option wins over a longer one it begins (`--login` beside `--login-class`),
    as in getopt_long. With `numeric`, a word `-N`, `--N` or `-+N` is an option (`nice -10`).
    With `complete`, the table lists every option of the program, so one it does not list, or
    an ambiguous prefix, is an option the policy cannot read: _option_scan stops there (#529).
    """
    letters: str = ""
    longs: frozenset = frozenset()
    optional: frozenset = frozenset()
    operands: object = 0
    no_command: frozenset = frozenset()
    shell: bool = False
    attached: str = ""
    flags: str = ""
    long_flags: frozenset = frozenset()
    numeric: bool = False
    complete: bool = False


_ENV = _Wrapper("uCSa", frozenset({"--unset", "--chdir", "--split-string", "--argv0"}),
                flags="i0v", long_flags=frozenset({
                    "--ignore-environment", "--null", "--block-signal", "--default-signal",
                    "--ignore-signal", "--list-signal-handling", "--debug", "--help",
                    "--version"}), complete=True)
# The options of the _WRAPPERS, read as getopt reads them, clusters included (`sudo -nu root`,
# #529): sudo 1.9, OpenBSD doas(1), GNU coreutils 9.4 and findutils 4.9, GNU time 1.9, bash 5,
# with the later coreutils options `env -a`/`--argv0` and `timeout -f` (`--foreground`, #530).
# Each table is complete: an option one does not list fails closed.
_WRAPPER_OPTIONS = {
    "sudo": _Wrapper("aCcDghpRrTtUu", frozenset({
        "--auth-type", "--close-from", "--login-class", "--chdir", "--group", "--host",
        "--prompt", "--chroot", "--role", "--type", "--command-timeout", "--other-user",
        "--user"}), flags="ABbEeHiKklNnPSsVv", long_flags=frozenset({
            "--askpass", "--bell", "--background", "--preserve-env", "--edit", "--set-home",
            "--help", "--login", "--remove-timestamp", "--reset-timestamp", "--list",
            "--no-update", "--non-interactive", "--preserve-groups", "--stdin", "--shell",
            "--version", "--validate"}), complete=True),
    "doas": _Wrapper("aCu", flags="Lns", complete=True),  # no NAME=value words (#512)
    "env": _ENV,
    "nice": _Wrapper("n", frozenset({"--adjustment"}), long_flags=frozenset({
        "--help", "--version"}), numeric=True, complete=True),
    "timeout": _Wrapper("ks", frozenset({"--kill-after", "--signal"}), flags="fpv",
                        long_flags=frozenset({"--preserve-status", "--foreground", "--verbose",
                                              "--help", "--version"}), complete=True),
    "exec": _Wrapper("a", flags="cl", long_flags=frozenset({"--help"}), complete=True),
    "time": _Wrapper("fo", frozenset({"--format", "--output"}), flags="apqvV",
                     long_flags=frozenset({"--append", "--portability", "--quiet", "--verbose",
                                           "--version", "--help"}), complete=True),
    "xargs": _Wrapper("adEILnPs", frozenset({
        "--arg-file", "--delimiter", "--max-args", "--max-procs", "--max-chars",
        "--process-slot-var"}), attached="eil", flags="0oprtx", long_flags=frozenset({
            "--null", "--eof", "--replace", "--max-lines", "--open-tty", "--interactive",
            "--no-run-if-empty", "--verbose", "--show-limits", "--exit", "--help",
            "--version"}), complete=True),
}
_NO_OPTIONS = _Wrapper()
_NUMERIC_OPTION = re.compile(r"-[-+]?\d")
# The duration of `timeout`, the word after its options whatever its form (#530): a number as
# strtod reads it, in the C locale or one with a decimal comma, hexadecimal included, `inf` or
# `infinity`, then an optional unit. Any other word fails closed (_unwrap_words).
_DURATION = re.compile(
    r"[+-]?(?:(?:\d+[.,]?\d*|[.,]\d+)(?:[eE][+-]?\d+)?"
    r"|0[xX](?:[0-9a-fA-F]+\.?[0-9a-fA-F]*|\.[0-9a-fA-F]+)(?:[pP][+-]?\d+)?"
    r"|(?i:inf(?:inity)?))[smhd]?\Z")
# The escapes of an `env -S` string outside single quotes, and what each stands for (#530).
_ENV_ESCAPES = {'"': '"', "#": "#", "$": "$", "'": "'", "\\": "\\", "f": "\f", "n": "\n",
                "r": "\r", "t": "\t", "v": "\v"}


# Their option tables: util-linux 2.39, GNU coreutils 9.4, numactl 2.0, systemd 255.
_PREFIX_WRAPPERS = {
    "stdbuf": _Wrapper("ioe", frozenset({"--input", "--output", "--error"})),
    "setsid": _Wrapper(),
    "ionice": _Wrapper("cnpPu", frozenset({"--class", "--classdata", "--pid", "--pgid", "--uid"}),
                       no_command=frozenset({"-p", "-P", "-u", "--pid", "--pgid", "--uid"})),
    "chrt": _Wrapper("TPD", frozenset({"--sched-runtime", "--sched-period", "--sched-deadline"}),
                     operands="number", no_command=frozenset({"-p", "--pid", "-m", "--max"})),
    "taskset": _Wrapper(operands=1, no_command=frozenset({"-p", "--pid"})),
    "numactl": _Wrapper("iwpPCNmMSfILo", frozenset({
        "--interleave", "--weighted-interleave", "--preferred", "--preferred-many",
        "--physcpubind", "--cpunodebind", "--membind", "--shmmode", "--shm", "--file",
        "--shmid", "--length", "--offset"})),
    "systemd-run": _Wrapper("HMupE", frozenset({
        "--host", "--machine", "--unit", "--property", "--description", "--slice",
        "--expand-environment", "--service-type", "--uid", "--gid", "--nice",
        "--working-directory", "--setenv", "--path-property", "--socket-property",
        "--on-active", "--on-boot", "--on-startup", "--on-unit-active", "--on-unit-inactive",
        "--on-calendar", "--timer-property"})),
    "chroot": _Wrapper(longs=frozenset({"--userspec", "--groups"}), operands=1, shell=True),
    "unshare": _Wrapper("RwSG", frozenset({
        "--root", "--wd", "--setuid", "--setgid", "--propagation", "--setgroups",
        "--monotonic", "--boottime", "--map-user", "--map-group", "--map-users",
        "--map-groups"}), shell=True),
    "nsenter": _Wrapper("tW", frozenset({"--target", "--wdns"}),
                        optional=frozenset({"-S", "-G", "--setuid", "--setgid"}), shell=True,
                        long_flags=frozenset({"--wd"})),  # `--wd[=dir]`, not `--wdns`
    "busybox": _Wrapper(),
}
# Programs that run a command given as one string, or in the middle of their words: each is
# read by _inner_commands.
_COMMAND_RUNNERS = {"find", "flock", "watch", "parallel", "script", "su", "runuser", "trap"}
_FIND_EXECS = {"-exec", "-execdir", "-ok", "-okdir"}
_FLOCK = _Wrapper("wEc", frozenset({"--timeout", "--wait", "--conflict-exit-code", "--command"}))
_WATCH = _Wrapper("nq", frozenset({"--interval", "--equexit"}))
_SCRIPT = _Wrapper("cIOBTmEo", frozenset({
    "--command", "--log-in", "--log-out", "--log-io", "--log-timing", "--logging-format",
    "--echo", "--output-limit"}))
_SU = _Wrapper("cgGswu", frozenset({
    "--command", "--session-command", "--group", "--supp-group", "--shell",
    "--whitelist-environment", "--user"}))
_PARALLEL = _Wrapper("jPSadEILnNsC", frozenset({
    "--jobs", "--max-procs", "--sshlogin", "--arg-file", "--delimiter", "--max-args",
    "--max-replace-args", "--max-chars", "--joblog", "--results", "--res", "--tmpdir",
    "--workdir", "--wd", "--env", "--timeout", "--delay", "--retries", "--tag-string",
    "--tagstring", "--colsep", "--sshloginfile", "--slf", "--basefile", "--bf", "--return",
    "--transferfile", "--tf", "--load", "--memfree", "--nice", "--block", "--block-size",
    "--blocksize", "--header", "--halt", "--halt-on-error", "--termseq", "--arg-sep",
    "--arg-file-sep", "--rpl", "--parens"}))
_PARALLEL_SOURCES = {":::", "::::", ":::+", "::::+"}
# GNU parallel options that change what it puts in place of a replacement string, and the
# replacement strings other than `{}` (`{.}`, `{/}`, `{1}`, `{= perl =}`): the policy computes
# only `{}`, so a shell given any of them is denied (#162).
_PARALLEL_REPLACE_OPTIONS = {
    "-I", "--replace", "-i", "--extensionreplace", "--er", "--basenamereplace", "--bnr",
    "--dirnamereplace", "--dnr", "--basenameextensionreplace", "--bner", "--seqreplace",
    "--slotreplace", "--rpl", "--plus", "-C", "--colsep", "--parens"}
_PARALLEL_REPLACEMENT = re.compile(r"\{(?!\})[^{}\s]*\}|\{=")
# GNU parallel options that leave one job per `:::` value and change neither the command nor
# its values (`man parallel`). Only a run with these options, a literal template, and one
# `:::` source is judged value by value. Every other option, recognised or not, makes the run
# a command built at run time, which asks (#162): among them the options that group values
# (`-n`/`--max-args`, `-N`/`--max-replace-args`, `-X`, `--xargs`, `-m`, `-L`/`-l`/
# `--max-lines`, `-s`/`--max-chars`), pair sources (`--link`, `--xapply`), read values or
# commands from input (`-a`/`--arg-file`, `--pipe`, `--pipepart`, `--cat`, `--fifo`,
# `--shebang`, `-d`, `-0`, `-E`), or change the separators and replacement strings
# (`--arg-sep`, `--arg-file-sep`, `-C`/`--colsep`, `-I`, `--rpl`, `--plus`, `--parens`).
_PARALLEL_PLAIN_OPTIONS = {
    "-j", "--jobs", "-P", "--max-procs", "-k", "--keep-order", "-q", "--quote", "-v",
    "--verbose", "--dry-run", "--tag", "--group", "--line-buffer", "--lb", "--halt",
    "--halt-on-error", "--timeout", "--delay", "--retries", "--joblog", "--progress", "--eta",
    "--bar", "--will-cite", "--no-notice", "--nice"}
RUNTIME_COMMAND_REASON = (
    "{} builds the commands it runs at run time (grouped or combined values, or input), "
    "which the policy cannot read; write each command out (template ADR 0016).")
# A redirection at the start of a word: bash takes it out wherever it stands, before the
# command word too (`>out git push`, `<<EOF sh`, `<<<'x' bash`). An operator that is the
# whole word takes the next word as its target.
_LEADING_REDIRECTION = re.compile(
    r"(?:\d+|\{[A-Za-z_][A-Za-z0-9_]*\})?(?:<<<|<<-|<<|<>|<&|<|>>|>&|>\||>|&>>|&>)")
HIDDEN_COMMAND_REASON = (
    "The policy cannot read the command {} runs (a command word built by expansion or "
    "substitution, commands read from input, or an option of the runner the policy does not "
    "know); write the command out (template ADR 0013).")
# Reserved words that may open a simple command (`if git push ...`, `do gh pr merge ...`).
_KEYWORDS = {"if", "then", "elif", "else", "fi", "while", "until", "do", "done", "!", "case",
             "esac"}
# git's global options, the one table every rule that reads them uses (#990, #998): the
# shared parser the gates match after (_strip_globals), the readers of `-c` and `--config-env`
# settings, the launch-start check of a subagent's subcommand (_git_unread_global_option), and
# the Reviewer's allowlist (_git_write). A closed list of git(1) OPTIONS in git 2.43.0 (`git
# help git`) and https://git-scm.com/docs/git#_options (git 2.56.0, which adds
# `--no-lazy-fetch` and `--no-advice`). git matches them exactly, with no abbreviation and no
# bundled short options (git.c, handle_options). Each maps to the forms git accepts, "next"
# (the value as the next word; the documentation writes `--git-dir=<path>`, and git.c also
# takes `--git-dir <path>`), "equals" (the value after `=`), and "none" (no value;
# `--exec-path` alone prints and exits), and to what a read-only agent may do with it:
# "passes" for a flag that changes no configuration, "prints" for one that prints and exits,
# and "" for one that is denied to it (it overrides configuration, or `-C`, which _git_write
# reads itself). An option the table does not know makes the command unreadable: it may take
# the next word as its value (git.c also reads the undocumented `--shallow-file <file>`).
_GIT_GLOBAL_OPTIONS = {
    "-v": (("none",), ""),
    "--version": (("none",), "prints"),
    "-h": (("none",), "prints"),
    "--help": (("none",), "prints"),
    "-C": (("next",), ""),
    "-c": (("next",), ""),
    "--config-env": (("next", "equals"), ""),
    "--exec-path": (("none", "equals"), "prints"),
    "--html-path": (("none",), "prints"),
    "--man-path": (("none",), "prints"),
    "--info-path": (("none",), "prints"),
    "-p": (("none",), ""),
    "--paginate": (("none",), ""),
    "-P": (("none",), "passes"),
    "--no-pager": (("none",), "passes"),
    "--git-dir": (("next", "equals"), ""),
    "--work-tree": (("next", "equals"), ""),
    "--namespace": (("next", "equals"), ""),
    "--bare": (("none",), ""),
    "--no-replace-objects": (("none",), "passes"),
    "--no-lazy-fetch": (("none",), ""),
    "--no-optional-locks": (("none",), "passes"),
    "--no-advice": (("none",), ""),
    "--literal-pathspecs": (("none",), "passes"),
    "--glob-pathspecs": (("none",), ""),
    "--noglob-pathspecs": (("none",), ""),
    "--icase-pathspecs": (("none",), ""),
    "--list-cmds": (("equals",), ""),
    "--attr-source": (("next", "equals"), ""),
}


def _git_global_options(form):
    """The options of _GIT_GLOBAL_OPTIONS that git accepts in `form`."""
    return frozenset(o for o, (forms, _) in _GIT_GLOBAL_OPTIONS.items() if form in forms)


# Those that take a value as the next word, after `=`, and none.
_GIT_GLOBAL_VALUE_OPTIONS = _git_global_options("next")
_GIT_GLOBAL_JOINED_OPTIONS = _git_global_options("equals")
_GIT_GLOBAL_FLAG_OPTIONS = _git_global_options("none")
# Global options that take their value as the next word. They come before the subcommand, so
# rules matching `git push` or `gh pr merge` must not see them (#107).
_GLOBAL_VALUE_OPTIONS = {
    "git": _GIT_GLOBAL_VALUE_OPTIONS,
    "gh": {"-R", "--repo"},
    "docker": {"-H", "--host", "-c", "--context", "--config", "-l", "--log-level",
               "--tlscacert", "--tlscert", "--tlskey"},
}
# docker's global short options (`docker --help`, docker CLI cli/flags/options.go): those that
# take no value and those that take one. docker reads them with pflag (#1686), which clusters
# short options (`-DH tcp://x`) and takes a value as the next word, attached (`-Htcp://x`,
# `-DHtcp://x`), or after `=` (`-H=tcp://x`, `-D=true`); see _docker_option_words.
_DOCKER_SHORT_FLAGS = frozenset("Dvh")
_DOCKER_SHORT_VALUES = frozenset("Hcl")
# docker's global long options that take no value, beside the value options above. A long
# option in neither may take the next word as its value (`--orchestrator swarm`, a hidden
# option of older releases), so _evaluate denies it (_docker_unknown_option, #1702).
_DOCKER_LONG_FLAGS = frozenset({"--debug", "--tls", "--tlsverify", "--version", "--help", "--"})
# docker's level of _GATED_SUBCOMMANDS, which _gated_unread_word knows by identity.
_DOCKER_GLOBAL_VALUES = frozenset(_GLOBAL_VALUE_OPTIONS["docker"])
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NAME_CHAR = re.compile(r"[A-Za-z0-9_]\Z")
# Programs that set the variables named before their command: env and sudo take every word
# with a `=` there as one (coreutils env.c, sudo's parse_args), not only bash's NAME=.
_ASSIGNING_WRAPPERS = {"env", "sudo"}
# `<<`, an optional `-`, and a delimiter word that ends there (`<<E'OF'` is not one).
_HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2(?=[\s;&|()<>]|$)")


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str = ""


# The deny reasons that name a stated form (#1229): a reason that says the form the command
# must take, and that the policy then judges, ends with this note. An agent may run the
# command once in exactly that form; a second deny stops the unit, as every other deny does
# (agent-delivery Section 2, A deny stops the unit). The agent never judges which denies name
# a form: only a reason that ends with the note does. The deny-redo check of gate_on_stop.py
# holds a copy (a test compares them), and a new form-naming reason appends it as the hidden
# gh body reason does. The unread python write's form is the file tools (FILE_TOOLS_FORM,
# #1321).
STATED_FORM_NOTE = ("Stated form: run the command once in the form this message names; a "
                    "second deny stops the unit (agent-delivery Section 2).")


# What a stated-form deny of one command of a compound line lets run (#1656, template ADR
# 0077): the hidden gh body reason puts it before STATED_FORM_NOTE when the line holds other
# commands; gate_on_stop.py's deny-redo check excuses exactly these runs.
_COMPOUND_FORM = ("This line holds other commands: run that gh command once in that form and "
                  "each other command of the line once as a line of its own, in its exact "
                  "words; the policy judges each line again (template ADR 0077).")


def names_form(reason):
    """Whether a deny reason names a stated form: it ends with STATED_FORM_NOTE."""
    return isinstance(reason, str) and reason.rstrip().endswith(STATED_FORM_NOTE)


@dataclass(frozen=True)
class Rule:
    """A rule over the normalized segment of each simple command (`pattern`, re.search).

    `assignments`, a regex or None, is for a project's RULES (#467, template ADR 0048): the
    rule then applies only when it also finds a match (re.search) in one of the command's
    leading assignments, as the shell makes the words (quotes removed, braces expanded,
    `$'...'` decoded, an expansion kept as written, a substitution read as a `$`). They are
    the `NAME=value` words before the program, those `env` and `sudo` take before it (any
    word with a `=`), through every wrapper the policy unwraps and the string of `env -S`,
    the values of `systemd-run -E` and `--setenv`, and the bare `NAME` of `env -u NAME`. A
    command the policy reads from a string (`sh -c`, `eval`, a heredoc or here-string fed to
    a shell) or runs as a runner's command (`xargs`, `find -exec`) also has the assignments of
    the command that runs it, before its own. Without it, a rule matches as before.

    `globals`, a regex or None, is also for a project's RULES (#1626): the rule then applies
    only when the command carries global options of its program, the words the segment
    leaves out between the program and its subcommand (`docker -H x`, `docker --context y`,
    `docker --config d`, `git -C z`; see _global_words), and the regex finds a match
    (re.search) in their text, quoted as the segment is (`-H tcp://10.0.0.5:2375`). Without
    it, a rule matches as before. A deny rule for `\\Adocker(?=\\s|\\Z)` with
    `globals=r"\\S"` keeps docker on the local daemon: it refuses every global option,
    `--debug` included. A regex that lists the options misses forms docker also takes, an
    attached value (`-Htcp://x`, `-cprod`) and a cluster (`-DH x`); refuse every option you
    have not checked, as an `exempt` does (setup Section 8).

    For example, a rule on assignments, in `.agents/policy/project_policy.py`:

        from policy import Rule
        # A listed name, or one not written out (`G${x}OFLAGS=`, `$(cmd)=`, xargs's `{}=`).
        GO_NAMES = (r"\\A(?:GOFLAGS|GOENV|GOTOOLCHAIN|CC|CXX|CGO_[A-Z]+FLAGS)(?:\\[|\\+?=|\\Z)"
                    r"|\\A(?![A-Za-z_][A-Za-z0-9_]*(?:\\[|\\+?=|\\Z))")
        RULES = [
            Rule("deny", r"\\Ago(?=\\s|\\Z)", "go reads flags from GOFLAGS.", "go-env",
                 assignments=GO_NAMES),
            # `export GOFLAGS=x; go test` is two statements: the export's words are its
            # arguments, not assignments, so a segment rule denies it.
            Rule("deny", r"\\A(?:export|declare|typeset|readonly|local)\\s.*\\bGOFLAGS\\b",
                 "Exporting GOFLAGS changes every later go command.", "go-env-export"),
        ]
    """
    action: str
    pattern: str
    reason: str
    id: str = ""
    assignments: object = None
    globals: object = None


def _assignment_end(word):
    """The index of the `=` that makes `word` one of bash's assignment words, or None.

    bash (Shell Parameters, Arrays) takes `NAME=`, `NAME+=`, `NAME[subscript]=`, and
    `NAME[subscript]+=`: NAME is `[A-Za-z_][A-Za-z0-9_]*`, and the subscript runs to its
    matching `]`, nested brackets counted. Any other word before the command is its name.
    """
    match = _NAME.match(word)
    if not match:
        return None
    k = match.end()
    if word[k:k + 1] == "[":
        depth = 0
        for j in range(k, len(word)):
            depth += (word[j] == "[") - (word[j] == "]")
            if not depth:
                break
        else:
            return None
        k = j + 1
    if word[k:k + 1] == "+":
        k += 1
    return k if word[k:k + 1] == "=" else None


def _assignment_word(word):
    """True when `word` is one of bash's assignment words (see _assignment_end)."""
    return _assignment_end(word) is not None


# The variables GNU parallel reads its options and its config from.
_PARALLEL_VARIABLES = {"PARALLEL", "PARALLEL_HOME"}
_PARALLEL_NAME = re.compile(r"(?:^|(?<=[\s;&|(]))PARALLEL")


def _parallel_assignment(word):
    """True when `word` (or the text from it to the end of a line) assigns PARALLEL or
    PARALLEL_HOME."""
    return _assignment_word(word) and _NAME.match(word).group() in _PARALLEL_VARIABLES


# The run-time slots (see _run_time_slots) of a command no runner adds words to.
_NOT_FED = (False, frozenset())


class _Command:
    """One simple command the policy judges.

    `words` are its program and arguments, global options kept (a tuple, or a _Words view);
    `segment` the normalized text rules match, global options removed (`globals` gives them,
    #1626); `workdir` the directory
    named by `git -C`, if any; `prefix` the assignments and wrappers stripped before the
    program; `raw` the simple command as typed, quotes kept; `heredocs`, with `mark`, each
    heredoc body as the shell feeds it, or None; `hidden` the wrapper whose command the policy
    cannot read, `runtime` the wrapper that builds its commands at run time, and `unread` the
    setting whose command the policy cannot read (#199), if any; `assignments` the
    assignments among the prefix words that a project rule matches (template ADR 0048);
    `fed` the run-time slots (see _run_time_slots) of the runners that run it, when one of
    them adds words to it at run time (#597).

    `segment` and `raw` may be given as a _Text, the text of a _Words view: each command of a
    chain then shares the words of the line, and writes out its text only when a check reads
    it (#375). A `raw` given so is `requoted`: _requoted's text of words the policy holds."""

    __slots__ = ("words", "_segment", "workdir", "prefix", "_raw", "heredocs", "hidden",
                 "runtime", "unread", "assignments", "fed")

    def __init__(self, words, segment, workdir=None, prefix=(), raw="", heredocs=(),
                 hidden="", runtime="", unread="", assignments=(), fed=_NOT_FED):
        self.words, self._segment, self.workdir, self.prefix = words, segment, workdir, prefix
        self._raw, self.heredocs, self.hidden, self.runtime = raw, heredocs, hidden, runtime
        self.unread, self.assignments, self.fed = unread, assignments, fed

    @property
    def segment(self):
        return str(self._segment)

    @property
    def raw(self):
        return str(self._raw)

    @property
    def globals(self):
        """The global options `segment` leaves out, as written (see _global_words, #1626)."""
        return _global_words(self.words)

    @property
    def requoted(self):
        """True when `raw` is _requoted's text of words the policy holds: it lexes back to
        them, and every brace in it is quoted (see _braces_overflow)."""
        return isinstance(self._raw, _Text)

    def _fields(self):
        return (tuple(self.words), self.segment, self.workdir, tuple(self.prefix), self.raw,
                self.heredocs, self.hidden, self.runtime, self.unread, self.fed)

    def __eq__(self, other):
        if not isinstance(other, _Command):
            return NotImplemented
        return self._fields() == other._fields()

    def __hash__(self):
        return hash(self._fields())

    def __repr__(self):
        return "_Command" + repr(self._fields())


# Rules match a normalized command segment: quotes removed, env assignments, shell keywords,
# wrappers (sudo, env, ...) and the program's global options (`git -C x`) stripped, program
# path reduced to its basename.
# The release tag message (#400, #456, git-orchestration Section 10), named in the tag asks: the
# text of MILESTONE_TITLE_PATTERN in scripts/release_tag.py, the one standard (template ADR 0041).
_RELEASE_TAG_MESSAGE = (" A release tag message is the milestone title verbatim,"
                        " `M<nn> — <Description> (v<version>)`, or, for a hotfix,"
                        " `Hotfix vX.Y.Z — <summary>` (three or four version parts)"
                        " (git-orchestration Section 10, Post-Merge Release Publishing).")

# Where a push destination starts and ends, for the tag, dev/main, and bot-branch rules
# (#411): after a space or a refspec's colon, and before a space or the end. Before the rules
# run, the policy writes a word that holds `* ? [ ~ ^ {` in single quotes (_requoted_word):
# `HEAD~1:main` reaches them as `'HEAD~1:main'` and `refs/tags/*` as `'refs/tags/*'`, so a
# quote may open the word and close it.
_DEST_START = r"(\s'?|:)"
_DEST_END = r"'?(\s|$)"


def _globs_naming(names):
    """A regex alternation of every refspec glob that matches one of `names`: the name with
    one `*`, the only wildcard git takes in a refspec, standing for any part of it."""
    globs = {name[:i] + "*" + name[j:]
             for name in names for i in range(len(name) + 1) for j in range(i, len(name) + 1)}
    return "|".join(map(re.escape, sorted(globs, key=lambda glob: (-len(glob), glob))))


# The destinations that name dev or main: git resolves one without refs/ against the remote's
# refs, so `heads/main` names refs/heads/main too (#404), and a glob that can match one of
# them (`refs/heads/*`, `refs/*`, `*`) pushes to it.
_DEV_MAIN_DESTINATIONS = tuple(prefix + branch for prefix in ("", "heads/", "refs/heads/")
                               for branch in ("main", "dev"))

# `docker compose run`'s own options (`docker compose run --help`), for the `--no-deps` exception
# of the compose-lifecycle rule (#625). An option word is a flag, an option that takes a value
# with the value as the next word or after `=`, or a short cluster; a value is a plain word or a
# simple quoted one, so an expansion or a substitution among the options matches nothing and the
# rule denies. Nothing after `--` or the service name is an option of `run`.
_RUN_PLAIN = r"""[^\s$`'"\\]"""
_RUN_VALUE = rf"""(?:{_RUN_PLAIN}+|'[^'$`\\]*'|"[^"$`\\]*")"""
_RUN_OPTION = (r"(?:--(?:cap-add|cap-drop|entrypoint|env|env-from-file|label|name|publish|pull|user"
               rf"|volume|workdir)(?:\s+|=){_RUN_VALUE}"
               r"|--(?:build|detach|dry-run|interactive|no-TTY|no-tty|no-deps|quiet|quiet-build|quiet-pull"
               rf"|remove-orphans|rm|service-ports|tty|use-aliases)(?:={_RUN_PLAIN}+)?"
               rf"|-[dTitqP]+|-[dTitqP]*[elpuvw](?:\s+{_RUN_VALUE}|{_RUN_PLAIN}+))")
_RUN_WITHOUT_DEPS = rf"run(?!(?:\s+{_RUN_OPTION})*\s+--no-deps(?:\s|$))"
# The compose-lifecycle verbs, which the rule's pattern and _compose_lifecycle share (#1819).
_COMPOSE_LIFECYCLE_VERBS = (r"(down|stop|restart|build|kill|rm|up|create|start|pause|unpause"
                            r"|scale|watch|" + _RUN_WITHOUT_DEPS + r")")

SHARED_RULES = (
    # Global options (`-f x.yml`, `-p name`, `--profile gpu`, `--file=x.yml`) may precede the subcommand,
    # with a value attached as pflag takes it (`-fx.yml`, `-f/srv/x.yml`, `-pproj`, #1686).
    # Every verb that creates, starts, recreates, suspends, or removes a service (#611), and
    # the two that do it as a side effect (#625): `watch` (a rebuild action rebuilds and
    # recreates the service) and `run` without its own `--no-deps` option (it starts the stopped
    # services the one it runs depends on; a `--no-deps` after the service name is the command's
    # argument). `run --no-deps` and the read verbs stay allowed.
    # The pattern reads an option value as one run without a leading dash or a space; the
    # rule also matches on the words as the shell splits them (_compose_lifecycle_matches),
    # where any value is read, `-` (a file on standard input) and a quoted value with a space
    # included (#1796, #1803). A value the shell builds at run time denies the command for
    # every caller, without asking the project's exempt() (_compose_unread_option, #1819).
    Rule("deny", r"^(docker-compose|docker compose)(\s+-\S+(\s+[^-\s]\S*)?)*\s+" + _COMPOSE_LIFECYCLE_VERBS + r"(\s|$)",
         "Destructive docker compose operations must be run manually by the user (AGENTS.md: Shared Infrastructure).",
         "compose-lifecycle"),
    # `docker container <verb>` is `docker <verb>`; a start, pause, or restart policy change
    # alters a shared container as much as a stop does (#611).
    # A Swarm service or stack update, scale, removal, or deployment recreates or removes the
    # shared service's tasks the same way (#625); `service`/`stack` ls, ps, logs, and inspect stay allowed.
    Rule("deny", r"^docker\s+((container\s+)?(stop|kill|rm|remove|restart|start|pause|unpause|update)|rmi|image\s+(rm|remove)|service\s+(create|update|scale|rm|remove|rollback)|stack\s+(deploy|up|rm|remove))(\s|$)",
         "Container lifecycle changes must be run manually by the user (AGENTS.md: Shared Infrastructure).",
         "container-termination"),
    # `system`, `volume`, `image`, `container`, `network`, `builder`, `buildx`: all delete shared state.
    Rule("deny", r"^docker\s+(\S+\s+)?prune\b",
         "docker prune commands must be run manually by the user (AGENTS.md: Shared Infrastructure).",
         "prune"),
    # `gmake` is GNU make under another name; `clean` prunes containers and build cache
    # (docker-operations, #1207). The programs are written out for _rule_programs.
    Rule("deny", r"^(make|gmake)\s+(down|restart|build|up|clean)\b",
         "Infrastructure make targets must be run manually by the user (AGENTS.md: Shared Infrastructure).",
         "make-infrastructure"),
    Rule("deny", r"^git\s+add\s+(.*\s)?(\.|-A|--all|:/|\S+/)(\s|$)",
         "Directory-level staging is prohibited; stage exact files (AGENTS.md: Commit Standards).",
         "directory-staging"),
    Rule("deny", r"^git\s+merge\s+(?!--abort\b|--continue\b|--quit\b)\S",
         "Local merges are prohibited; integrate through a pull request (AGENTS.md: No Local Merges).",
         "local-merge"),
    Rule("ask", r"^gh\s+pr\s+merge\b",
         "Merging a pull request requires explicit user approval (AGENTS.md: Human-in-the-Loop Gates)."),
    # The same merge through the GitHub API (REST, GraphQL, or a direct branch merge); agents
    # merge only through scripts/agent_merge.py (template ADR 0007).
    Rule("ask", r"^gh\s+api\b.*\bpulls/[^/\s]+/merge\b",
         "Merging through the GitHub API is a PR merge; agents merge only with scripts/agent_merge.py (template ADR 0007)."),
    Rule("ask", r"^gh\s+api\s+graphql\b.*\b(mergePullRequest|enablePullRequestAutoMerge|enqueuePullRequest|mergeBranch)\b",
         "Merging through the GitHub API is a PR merge; agents merge only with scripts/agent_merge.py (template ADR 0007)."),
    Rule("ask", r"^gh\s+api\b.*\brepos/[^/\s]+/[^/\s]+/merges\b",
         "Merging branches through the GitHub API requires explicit user approval (AGENTS.md: Human-in-the-Loop Gates)."),
    # Other ways around the merge gate (ported from the Neo project): retargeting a PR, writing
    # branch refs or PR fields through the API, and pushing straight to dev or main. These catch
    # mistakes; GitHub branch protection is what enforces that dev and main change only through
    # reviewed pull requests.
    Rule("ask", r"^gh\s+pr\s+edit\b.*\s(--base\b|-B\b)",
         "Changing a pull request's base branch requires explicit user approval (AGENTS.md: Human-in-the-Loop Gates)."),
    Rule("ask", r"^gh\s+api\b(?=.*(\s-X\s*|\s--method[\s=]+)(PUT|PATCH|POST|DELETE)\b"
                r"|.*\s(-f|-F|--field|--raw-field|--input)(\s|=))"
                r".*repos/\S+/(git/refs\S*|pulls/[0-9]+(/update-branch)?)(\s|$)",
         "Changing a pull request or branch through the API requires explicit user approval (AGENTS.md: Human-in-the-Loop Gates)."),
    # Writes that update a branch without naming it where the push rules look (#410): a
    # contents API write commits to its `branch` field, or to the default branch without one
    # (a non-GET method, or fields or input, which make gh send a POST), and `git send-pack`
    # updates the refs it is given without git push's options. _bot_branch_rules denies
    # either when it names a bot's branch.
    Rule("ask", r"^gh\s+api\b(?=.*repos/[^/\s]+/[^/\s]+/contents(/|\?|'?(\s|$)))"
                r"(?=.*(\s-X\s*|\s--method[\s=]+)(?!(?i:GET)\b)\w"
                r"|(?!.*(\s-X\s*|\s--method[\s=]+)(?i:GET)\b)"
                r".*\s(-[A-Za-z]*[fF]|(--field|--raw-field|--input)\b))",
         "Writing a file through the GitHub contents API commits to a branch (the default "
         "branch when it names none) without a push the policy can judge; push the commit with "
         "git push naming the branch, or ask the maintainer (AGENTS.md: Human-in-the-Loop Gates)."),
    # Help alone (`-h`, `--help`) sends nothing and stays as before; any other argument asks.
    Rule("ask", r"^git\s+send-pack\b(?!\s+(-h|--help)\s*$)",
         "git send-pack updates the remote's refs without the push rules seeing their "
         "destination; push with git push naming the branch, or ask the maintainer "
         "(AGENTS.md: Human-in-the-Loop Gates)."),
    # The CLI form of the REST update-branch call: both push a head no reviewer has seen, and
    # --rebase rewrites it (#98). The plain merge form asks too, like the REST call.
    Rule("ask", r"^gh\s+pr\s+update-branch\b",
         "Changing a pull request or branch through the API requires explicit user approval (AGENTS.md: Human-in-the-Loop Gates)."),
    Rule("ask", r"^gh\s+api\s+graphql\b.*(=@|\b(updatePullRequest|updatePullRequestBranch|updateRef|updateRefs"
                r"|createRef|deleteRef|createCommitOnBranch)\b)",
         "Changing a pull request or branch through the API requires explicit user approval (AGENTS.md: Human-in-the-Loop Gates)."),
    # A destination that names dev or main, or a glob that can match one (_DEV_MAIN_DESTINATIONS).
    Rule("ask", rf"^git\s+(http-)?push\b.*({_DEST_START}\+?(((refs/)?heads/)?(main|dev)"
                rf"|{_globs_naming(_DEV_MAIN_DESTINATIONS)}){_DEST_END}|\s--(all|mirror)\b)",
         "Pushing to dev or main requires explicit user approval (AGENTS.md: No Local Merges)."),
    Rule("ask", r"^gh\s+release\s+(create|delete|edit|upload)\b",
         "Creating or changing a release requires explicit user approval (AGENTS.md: Human-in-the-Loop Gates)."),
    # A `git tag` that git runs in list mode passes too, whatever its first word (#193): the
    # evaluation skips this rule for a command _git_tag_read accepts (template ADR 0016).
    Rule("ask", r"^git\s+tag\s+(?!-l\b|--list\b|-n\d*\b|--contains\b|--points-at\b|-v\b|--verify\b)\S",
         "Creating or deleting tags requires explicit user approval (AGENTS.md: Human-in-the-Loop Gates)."
         + _RELEASE_TAG_MESSAGE, "tag-gate"),
    # A push whose destination is a tag (#411), read as the dev/main rule reads it: the part
    # of a refspec after its colon, or a refspec without one, after an optional `+`. git
    # resolves `tags/v1` against the remote's refs, so it names refs/tags/v1, while
    # refs/heads/tags/x is a branch. A bare name may be a branch or a tag and the policy does
    # not see local refs, so it asks for the names release tags take (`v1`, `v1.2.3`).
    Rule("ask", rf"^git\s+(http-)?push\b.*(\s--tags\b|\s--follow-tags\b|\s'?refs/tags/"
                rf"|{_DEST_START}\+?(refs/)?tags/[^\s:]*{_DEST_END}"
                rf"|{_DEST_START}\+?v\d+(\.\d+)*{_DEST_END})",
         "Pushing tags requires explicit user approval (AGENTS.md: Human-in-the-Loop Gates)."
         + _RELEASE_TAG_MESSAGE),
    # A push that deletes a remote ref (#462, template ADR 0046), after the dev/main and tag
    # rules so a delete of one gives their reason: `--delete` and its abbreviations, `-d` in
    # any group of short flags (and `git http-push -D`), a refspec with an empty source
    # (`:<ref>`, `+:<ref>`; the matching refspec `:` alone asks as an unnamed destination),
    # and `--prune` and `--mirror`, which delete the remote refs without a local counterpart.
    # A word that only looks like one of them, such as an option's value, asks too.
    Rule("ask", r"^git\s+(http-)?push\b.*(\s-[^-\s]*[dD]"
                r"|\s--(de|del|dele|delet|delete|pru|prun|prune|m|mi|mir|mirr|mirro|mirror)"
                r"(=|\s|$)|\s'?\+?:[^\s'])",
         "Deleting a remote ref (git push --delete, -d, :<ref>, --prune, --mirror, or a source "
         "the policy cannot read, which may be empty) requires explicit user approval "
         "(AGENTS.md: Human-in-the-Loop Gates).",
         "remote-ref-delete"),
    Rule("ask", r"^gh\s+issue\s+close\b",
         "Closing a ticket requires explicit user approval (AGENTS.md: Human-in-the-Loop Gates)."),
    # The three record rules deny a command that names a record unless _record_mention rules
    # out a write: a read, a commit message, or a gh body naming one passes (#1281).
    # The record of reviewer verdicts that scripts/agent_merge.py trusts (template ADR 0014).
    Rule("deny", r"verdicts\.jsonl",
         "The verdict record is written only by the policy hook (template ADR 0014).",
         "verdict-record"),
    # The launch record scripts/agent_launch.py appends (template ADR 0063).
    Rule("deny", r"launches\.jsonl",
         "The launch record is written only by scripts/agent_launch.py (template ADR 0063).",
         "launch-record"),
    # The log of every merge decision scripts/agent_merge.py made (template ADR 0014, amendment).
    Rule("deny", r"merge-decisions\.jsonl",
         "The merge decision log is written only by scripts/agent_merge.py (template ADR 0014).",
         "merge-decision-log"),
)
# The shared tag gate, which passes the list forms of `git tag` (#193).
_TAG_LIST_RULES = frozenset(rule for rule in SHARED_RULES if rule.id == "tag-gate")
_LOCAL_MERGE_RULE = next(rule for rule in SHARED_RULES if rule.id == "local-merge")
# The record rules judge a write, not a mention (#1281, template ADR 0014, amendment): a
# command that names a record passes them only when _record_mention rules out a write.
_RECORD_RULES = frozenset(rule for rule in SHARED_RULES if rule.id in (
    "verdict-record", "launch-record", "merge-decision-log"))
# Programs that read the files they name and write only to standard output: none has an
# option that writes a file or runs a command.
_RECORD_READERS = frozenset({"cat", "grep", "egrep", "fgrep", "head", "tail", "wc"})
# The gh subcommands that post text, where a record's name is only quoted.
_RECORD_POSTS = frozenset({("pr", "comment"), ("pr", "create"), ("pr", "edit"),
                           ("pr", "review"), ("issue", "comment"), ("issue", "create"),
                           ("issue", "edit")})
# What may make a reader's name run another program: a function or alias definition, a
# file sourced into the shell (`.` reaches the rules as an empty word, as a program built by
# a substitution does), a builtin turned off or a command path set, or a new PATH.
_RECORD_RENAMERS = frozenset({"alias", "function", "source", ".", "", "enable", "hash"})
_RECORD_DEFINITION = re.compile(r"[^\s;&|()<>]\s*\(\s*\)")
_RECORD_PATH = re.compile(r"(?:PATH|BASH_ENV|ENV)\+?=")
_RECORD_GLOB = re.compile(r"[*?\[]")


def _record_reader(words):
    """Whether `words` run a program that only reads or quotes what it names: a reader of
    _RECORD_READERS by its bare name, `git commit` with no global option, or a gh subcommand
    of _RECORD_POSTS."""
    if not words:
        return False
    name = words[0]
    return (name in _RECORD_READERS or name == "git" and words[1:2] == ["commit"]
            or name == "gh" and tuple(words[1:3]) in _RECORD_POSTS)


def _record_renamed(command, commands):
    """Whether the line may change what a reader's name runs (_RECORD_RENAMERS,
    _RECORD_DEFINITION, _RECORD_PATH): then no command of it is read as a mention."""
    return bool(_RECORD_DEFINITION.search(command)) or any(
        c.words and c.words[0] in _RECORD_RENAMERS
        or any(_RECORD_PATH.match(word) for word in itertools.chain(c.prefix, c.words))
        for c in commands)


# The words a printer of `_record_printed` is typed in: a whole single-quoted word, a whole
# double-quoted word the shell expands nothing in, a bare word, or an output redirection to
# a literal path, each followed by a blank or the end of the command.
_RECORD_PRINTER_WORD = re.compile(
    r"\s*(?:'([^']*)'|\"([^\"$`\\!]*)\"|([\w@%+=:,./-]+)"
    r"|[12]?>>?[ \t]*(?:'[^']*'|[\w@%+=:,./~-]+))(?=\s|$)")
_RECORD_PRINTERS = frozenset({"echo", "printf"})
# A path under the git directory, where a printer of `_record_printed` writes nothing.
_RECORD_GIT_DIR = re.compile(r"(?:^|/)\.git(?:/|$)", re.IGNORECASE)


def _record_printed(rule, c, command, commands, targets):
    """Whether `c`, an `echo` or `printf` that names the record of the record rule `rule`,
    only prints that name (#1861 AC3; template ADR 0070, Classes added with ticket 104.3).

    The record is named in whole quoted words alone (`_RECORD_PRINTER_WORD`): a bare word
    that names it keeps the deny, as does any word the shell expands. Every command of the
    line is a bare text program (`_launch_text_only`, never a git or gh subcommand) on a
    text line (`_launch_text_line`), so no shell, interpreter, runner, or `tee` reads what
    the printer prints, and every output redirection of the line (`targets`) is a path
    outside the git directory. `_record_mention` adds its own conditions."""
    words = list(c.words)
    if not (words and words[0] in _RECORD_PRINTERS and all(
            other.words and not other.prefix and _launch_text_only(other.words)
            and other.words[0] not in _LAUNCH_TEXT_SUBCOMMANDS for other in commands)):
        return False
    i, raw = 0, c.raw
    while raw[i:].strip(" \t\n"):
        match = _RECORD_PRINTER_WORD.match(raw, i)
        if not match:
            return False
        if match.group(3) is not None and re.search(rule.pattern, match.group(3)):
            return False
        i = match.end()
    return (not any(_RECORD_GIT_DIR.search(target) for target, _ in targets)
            and _launch_text_line(command, _launch_coprocs(commands)))


def _record_mention(rule, c, command, commands):
    """Whether `c`, a command of the line `command` that the record rule `rule` matches, only
    names the record (#1281): it reads a file or quotes text (_record_reader) or prints its
    quoted name (_record_printed, #1861), no wrapper, assignment, or runner comes before it,
    the line renames no reader (_record_renamed), and no output redirection of the line, a
    compound command's included, lands in the record or goes where the policy cannot read
    (an expansion, a glob, text it cannot lex). Anything else may write the record, and the
    rule denies it as before (fail closed)."""
    words = list(c.words)
    # A requoted command is one a runner or a string runs, and its text holds no redirection
    # _launch_line_texts reads; the program word as typed must be the bare name (`./cat`
    # and `/tmp/cat` reach the rules as `cat`).
    if (c.prefix or c.hidden or c.runtime or c.unread or c.fed != _NOT_FED or c.requoted
            or _record_renamed(command, commands)):
        return False
    typed = _lex(c.raw)
    if not typed or typed[0][0] != words[0] or typed[0][1]:
        return False
    targets, _ = _launch_redirects(_launch_line_texts(command, commands))
    if any(unread or not target or _RECORD_GLOB.search(target)
           or re.search(rule.pattern, target) for target, unread in targets):
        return False
    return _record_reader(words) or _record_printed(rule, c, command, commands, targets)


# An unquoted process substitution (`<(`, `>(`) in a word's shape.
_RECORD_PROCESS_SUBSTITUTION = re.compile(r"[<>]\(")


def _record_substitution_write(rule, command, commands):
    """Whether the line `command`, which holds a `<(` or `>(`, may write the record of the
    record rule `rule` whether or not a command of it matched the rule (second review of PR
    #1312). _split cuts a process substitution out of its word (`cat x <(true)>REC` reads as
    `cat x <`, `true`, `>REC`), so the target after it belongs to no command the rule
    matches. Such a line fails closed: it may write the record when an output redirection of
    the line lands in the record, or when it names the record and holds an unquoted process
    substitution. A line the policy cannot lex is read with its quotes and backslashes
    removed. A line without `<(` or `>(` is judged by the rule's matches alone.

    The line is read with every backslash-newline removed, as bash joins the lines before
    it reads a word, so `<\\`, a newline, and `(true)` is a `<(` (third review of PR #1312).
    Removing one inside single quotes too only finds more substitutions, which fails
    closed."""
    joined = command.replace("\\\n", "")
    if "<(" not in joined and ">(" not in joined:
        return False
    targets, _ = _launch_redirects(_launch_line_texts(command, commands))
    if any(re.search(rule.pattern, target) for target, _ in targets):
        return True
    words = _lex(command)
    if words is None:
        return bool(re.search(rule.pattern, re.sub(r"[\"'\\]", "", joined)))
    return (any(_RECORD_PROCESS_SUBSTITUTION.search(getattr(shape, "aligned", shape))
                for _, _, shape, _ in words)
            and any(re.search(rule.pattern, word) for word, _, _, _ in words))


# The make rule judges each target of a make command as `make <target>` too, wherever it sits
# after make's options and their values (_make_targets, #1084).
_MAKE_RULE = next(rule for rule in SHARED_RULES if rule.id == "make-infrastructure")
# The names GNU make is installed as (#1207).
_MAKE_PROGRAMS = frozenset({"make", "gmake"})
# GNU make's options that take the next word as their value (`make --help`): the long forms,
# each with the short option it names, and a group of short flags that ends in one (`-C dir`,
# `-sC dir`). An attached value (`-Cdir`, `--directory=dir`) is part of the option's word. An
# option the policy does not know takes no value here, so the word after it is judged as a
# target.
_MAKE_VALUE_OPTIONS = {
    "--directory": "C", "--file": "f", "--makefile": "f", "--include-dir": "I",
    "--old-file": "o", "--assume-old": "o", "--what-if": "W", "--new-file": "W",
    "--assume-new": "W", "--eval": "E"}
# Every long option of GNU make 4.x (main.c `switches` and `long_option_aliases`), for the
# abbreviations getopt_long reads (#1207). The internal ones that take a value (jobserver,
# sync-mutex, temp-stdin) are not in _MAKE_VALUE_OPTIONS: the word after one is judged as a
# target, which fails closed. Listing the options of every 4.x release can only make a prefix
# ambiguous where one release reads it, which fails closed too.
_MAKE_LONG_OPTIONS = frozenset(_MAKE_VALUE_OPTIONS) | frozenset(f"--{name}" for name in (
    "always-make", "environment-overrides", "help", "ignore-errors", "keep-going",
    "check-symlink-times", "just-print", "dry-run", "recon", "print-data-base", "question",
    "no-builtin-rules", "no-builtin-variables", "silent", "quiet", "no-silent",
    "no-keep-going", "stop", "touch", "version", "print-directory", "no-print-directory",
    "jobs", "load-average", "max-load", "output-sync", "debug", "trace",
    "warn-undefined-variables", "shuffle", "jobserver-auth", "jobserver-fds",
    "jobserver-style", "sync-mutex", "temp-stdin"))
_MAKE_VALUE_GROUP = re.compile(r"-[bBdehikLmnpqrRsStvw]*[CEfIoW]\Z")


def _make_long_value(word):
    """True when GNU make reads the long option `word` (no `=value`) as taking the next word
    as its value (#1207): a name of _MAKE_VALUE_OPTIONS, or a prefix of long options that all
    take a value and name the same short option, which getopt_long reads as that option
    (`--dir` is `--directory`, `--assume-n` is `--assume-new`). A prefix of options that differ
    (`--d`, `--assume`) is ambiguous: make stops without running, and the policy reads it as
    taking no value, so the word after it is judged as a target (fail closed)."""
    if word in _MAKE_LONG_OPTIONS:
        return word in _MAKE_VALUE_OPTIONS
    names = {_MAKE_VALUE_OPTIONS.get(name) for name in _MAKE_LONG_OPTIONS
             if name.startswith(word)}
    return len(names) == 1 and None not in names


def _make_value_option(word):
    """True when the make option `word` takes the next word as its value."""
    return (_MAKE_VALUE_GROUP.match(word) is not None
            or word.startswith("--") and "=" not in word and _make_long_value(word))


def _make_targets(words):
    """The targets of the make command `words`: every word after `make` that is not an
    option, an option's value (_make_value_option), or a variable assignment
    (_MAKE_ASSIGNMENT). After `--`, a word starting with `-` is a target too."""
    targets, options, k = [], True, 1
    while k < len(words):
        word = words[k]
        k += 1
        if options and word == "--":
            options = False
        elif options and word.startswith("-") and word != "-":
            if _make_value_option(word):
                k += 1
        elif not _MAKE_ASSIGNMENT.match(word):
            targets.append(word)
    return targets


def _make_target_matches(rule, c):
    """True when `rule`, the make rule, matches `make <target>` for a target of the command
    `c` (#1084): an option before a denied target, or another target, does not hide it."""
    return (rule is _MAKE_RULE and c.words[:1] in (["make"], ["gmake"]) and any(
        re.search(rule.pattern, f"make {shlex.quote(target)}")
        for target in _make_targets(c.words)))


_COMPOSE_RULE = next(rule for rule in SHARED_RULES if rule.id == "compose-lifecycle")
_COMPOSE_LIFECYCLE = re.compile(_COMPOSE_LIFECYCLE_VERBS + r"(\s|$)")


def _compose_reading(words):
    """`(options, rest)` for the words of a docker compose command, global options kept:
    `options` its global options before the subcommand, docker's own first, each as the
    tuple of its words (`("-p", "a b")`, `("-pproj",)`), read as pflag reads them, and `rest`
    the words from the subcommand on. None when `words` run no docker compose, or hold an
    option the tables do not know, which _docker_unknown_option denies (#1819)."""
    if not words or words[0] not in ("docker", "docker-compose"):
        return None
    words = list(words)
    reads = ((_compose_option_words,) if words[0] == "docker-compose"
             else (_docker_option_words, _compose_option_words))
    options, i, n = [], 1, len(words)
    for level, read in enumerate(reads):
        if level:
            if i >= n or words[i] != "compose":
                return None
            i += 1
        while i < n and words[i].startswith("-") and words[i] != "-":
            step = read(words[i])
            if step is None:
                return None
            options.append(tuple(words[i:i + step]))
            i += step
    return options, words[i:]


def _compose_lifecycle(words):
    """The global options of the docker compose command `words` when its subcommand is a
    compose-lifecycle verb, read from the words as the shell splits them, so a value of `-` or
    a quoted value with a space does not hide it (#1796, #1803); None otherwise."""
    reading = _compose_reading(words)
    if reading is None or not reading[1]:
        return None
    options, rest = reading
    return options if _COMPOSE_LIFECYCLE.match(shlex.join(rest)) else None


def _compose_lifecycle_matches(rule, c):
    """True when `rule`, the compose-lifecycle rule, matches the command `c` by its words
    (_compose_lifecycle, #1819), wherever its pattern over the segment does not."""
    return rule is _COMPOSE_RULE and _compose_lifecycle(c.words) is not None


_COMPOSE_UNREAD_OPTION_REASON = (
    "The policy cannot read the global option {} before the docker compose lifecycle verb: the "
    "shell builds its value at run time (a variable, a substitution, a process substitution, "
    "a `~`, a glob, or a brace), so the policy cannot tell which project the command "
    "stops, starts, or removes, and no project exemption applies; write the value out, and run "
    "the lifecycle command yourself if it is needed (AGENTS.md: Shared Infrastructure, #1819).")


def _compose_unread_option(commands):
    """The first global option of a docker compose lifecycle command among `commands`
    (marked: a substitution keeps a `$`) whose words hold an expansion the shell makes at
    run time, or None (#1819): the command is denied to every caller, and the project's
    exempt() is not asked about a name the policy did not read."""
    for c in commands:
        for option in _compose_lifecycle(c.words) or ():
            if any("$" in word or "`" in word for word in option):
                return option[0]
    return None


def _compose_substituted_option(command, commands):
    """The first global option of a docker compose command among `commands` whose value is
    a process substitution, or None (review of PR #1821). _split cuts a `<(...)` or `>(...)`
    out of its word (see _record_substitution_write), so the option takes the cut `<` or `>`
    as its value and the subcommand lands in a command of its own: whatever it is, the
    policy did not read it, nor the file the option names. The line is read with every
    backslash-newline removed, as bash joins the lines before it reads a word."""
    joined = command.replace("\\\n", "")
    if "<(" not in joined and ">(" not in joined:
        return None
    for c in commands:
        reading = _compose_reading(c.words)
        for option in reading[0] if reading else ():
            if option[-1].endswith(("<", ">")):
                return option[0]
    return None


# An unquoted tilde or glob character in a word's shape (_word_shapes), which the shell
# expands without a `$` or a backtick (review of PR #1821).
_COMPOSE_EXPANDED_VALUE = re.compile(r"[~*?\[]")


def _compose_typed_words(c):
    """`(word, braced, shape)` for each of the words of the docker compose command `c`, read
    from `c.raw` as _git_typed_shapes reads it. `braced` is True for a word a brace expansion
    made: it expands, holds no unquoted `$` or backtick, and the raw text has a `{`. When the
    typing is unknown, each word stands as it reads, its characters unquoted (fail closed)."""
    words = list(c.words)
    lexed = None if c.requoted else _lex(c.raw)
    offset = len(lexed) - len(words) if lexed else -1
    if offset < 0 or any(lexed[offset + i][0] != words[i] for i in range(1, len(words))):
        return [(word, False, word) for word in words]
    brace = "{" in c.raw
    return [(word, brace and expands and "$" not in shape and "`" not in shape, shape)
            for word, (_, expands, shape, _) in zip(words, lexed[offset:])]


def _compose_expanded_option(commands):
    """The first global option of a docker compose lifecycle command among `commands`
    whose value the shell expands without a `$` or a backtick, or None (review of PR #1821):
    an unquoted tilde, glob character, or brace expansion. exempt() would see the text as
    typed, not the name the shell makes. A brace expansion adds words, which may move the
    verb (`-p {a,b} down` runs `-p a b down`): each run of braced words is read as the one
    word it was typed as, so the verb after it is found."""
    for c in commands:
        if not c.words or c.words[0] not in ("docker", "docker-compose"):
            continue
        kept = []
        for word, braced, shape in _compose_typed_words(c):
            if not (braced and kept and kept[-1][1]):
                kept.append((word, braced, getattr(shape, "aligned", shape)))
        pos = 1
        for option in _compose_lifecycle([word for word, _, _ in kept]) or ():
            while kept[pos][0] != option[0]:
                pos += 1
            if any(braced or _COMPOSE_EXPANDED_VALUE.search(shape)
                   for _, braced, shape in kept[pos:pos + len(option)]):
                return option[0]
            pos += len(option)
    return None


_COMPOSE_EXPANDED_VERB_REASON = (
    "The policy cannot read the docker compose subcommand {}: the shell expands its unquoted "
    "`~` or glob character at run time, so it may become a lifecycle verb that stops, starts, "
    "or removes a service, and no project exemption applies; write the subcommand out, and "
    "run the lifecycle command yourself if it is needed (AGENTS.md: Shared Infrastructure, "
    "#1822).")


def _compose_expanded_verb(commands):
    """The subcommand word, as typed, of the first docker compose command among `commands`
    whose subcommand holds an unquoted tilde or glob character, or None (#1822): the shell
    may turn it into a lifecycle verb from a file name, so the command is denied to every
    caller and the project's exempt() is not asked. The subcommand is read from the words
    the shell runs, a brace's words included; a word whose typing is unknown counts as
    unquoted (_compose_typed_words, fail closed)."""
    for c in commands:
        if not c.words or c.words[0] not in ("docker", "docker-compose"):
            continue
        typed = _compose_typed_words(c)
        reading = _compose_reading([word for word, _, _ in typed])
        if reading is None or not reading[1]:
            continue
        word, _, shape = typed[len(typed) - len(reading[1])]
        if _COMPOSE_EXPANDED_VALUE.search(getattr(shape, "aligned", shape)):
            return word
    return None


# The only rules a project may exempt commands from (template ADR 0009): operations on its own
# services. Gates (merges, tags, releases, issue closing, pushes to dev/main), staging, local
# merges, and pruning are never exemptable.
EXEMPTABLE = frozenset({"compose-lifecycle", "container-termination", "make-infrastructure"})
_DEFAULT = object()

# Bot branches (template ADR 0031, #404): agents never push to, force, or delete the branch of
# a bot's PR; the maintainer handles bot PRs. Every command the hook sees comes from an agent,
# the main session included, so the rule denies every caller. Like the dev/main rule, it reads
# each destination a push names: the part of a refspec after its colon, or a refspec without
# one. A push that names none (`git push`, `git push origin HEAD`) takes it from git's
# configuration, which the policy cannot see, so it asks (_push_decision, #410).
DEFAULT_BOT_BRANCH_PREFIXES = ("dependabot/", "renovate/")
BOT_BRANCH_RULE_ID = "bot-branch-push"


def _branch_prefix(entry):
    return isinstance(entry, str) and entry != "" and not re.search(r"[\s:]", entry)


def bot_branch_prefixes(config):
    """config["bot_branch_prefixes"]; a malformed value fails closed to the default prefixes,
    with every valid entry of a list kept. An empty list turns the rule off."""
    value = config.get("bot_branch_prefixes", list(DEFAULT_BOT_BRANCH_PREFIXES))
    if isinstance(value, list) and all(map(_branch_prefix, value)):
        return tuple(value)
    valid = [entry for entry in value if _branch_prefix(entry)] if isinstance(value, list) else []
    return DEFAULT_BOT_BRANCH_PREFIXES + tuple(
        entry for entry in valid if entry not in DEFAULT_BOT_BRANCH_PREFIXES)


def _bot_branch_rules(config):
    prefixes = bot_branch_prefixes(config)
    if not prefixes:
        return ()
    names = "|".join(map(re.escape, prefixes))
    reason = (f"Agents never push to, force, or delete a bot's branch "
              f"({', '.join(prefixes)}); bot PRs are maintenance, which the maintainer "
              f"handles (template ADR 0031).")
    # `git send-pack` takes refspecs as git push does, and a contents API write names its
    # branch in a `branch` field (#410).
    return (Rule("deny", rf"^git\s+(push|http-push|send-pack)\b.*{_DEST_START}\+?((refs/)?heads/)?"
                         rf"({names})[^\s:]*{_DEST_END}", reason, BOT_BRANCH_RULE_ID),
            Rule("deny", rf"^gh\s+api\b(?=.*repos/[^/\s]+/[^/\s]+/contents\b)"
                         rf".*\s(-[A-Za-z]*[fF]\s*|--(raw-)?field[\s=]\s*)'?branch="
                         rf"((refs/)?heads/)?({names})", reason, BOT_BRANCH_RULE_ID))


# ---- Push destinations the command line does not name (#410) ------------------------------
# The push rules above read the destinations a `git push` writes out. A push without one
# takes it from the checkout's configuration (the upstream, push.default, remote.<name>.push),
# and a destination from a variable or a substitution is known only at run time; the policy
# sees neither, so both ask. The adapters pass no branch state: the command may change the
# branch before it pushes (`gh pr checkout 5 && git push`), and every push the template's
# procedures write names its branch (`git push -u origin <branch>`, `git push origin
# HEAD:refs/heads/<branch>`); the helper scripts push from their own process, which the hook
# does not see.
UNNAMED_PUSH_REASON = (
    "This push does not name its destination on the command line (a bare git push, a remote "
    "alone, HEAD, @, the matching refspec `:`, or a destination from a variable or a command "
    "substitution), so the policy cannot see whether it updates dev, main, a tag, or a bot's "
    "branch; name the branch: `git push -u origin <branch>`, or `git push origin "
    "HEAD:refs/heads/<branch>` (AGENTS.md: Human-in-the-Loop Gates).")
# `git push` options that take a value, which a separate word can hold; a long option is
# matched by any prefix of its name, as git accepts a unique abbreviation.
_PUSH_VALUE_OPTIONS = ("--repo", "--push-option", "--receive-pack", "--exec",
                       "--recurse-submodules")
# Sources that push to the branch HEAD is on, or with push.default=upstream to its upstream,
# in any case: on a case-insensitive filesystem git may read `head` as HEAD (#440).
_UNNAMED_SOURCES = {"HEAD", "@"}
# The refs a glob destination is compared with (_glob_rules): a tag's, as the tag rule reads
# one, and the release tag names (`v1`, `v1.2.3`); dev's and main's (_DEV_MAIN_DESTINATIONS).
_TAG_PREFIXES = ("refs/tags/", "tags/")
_RELEASE_NAME_START = re.compile(r"(v(\d+(\.\d*)*)?)?\Z")
# The rules whose reason a glob that can match their ref gives.
_TAG_PUSH_RULE = next(rule for rule in SHARED_RULES if "--follow-tags" in rule.pattern)
_DEV_MAIN_PUSH_RULE = next(rule for rule in SHARED_RULES if "--(all|mirror)" in rule.pattern)
_REMOTE_DELETE_RULE = next(rule for rule in SHARED_RULES if rule.id == "remote-ref-delete")


def _push_positionals(args):
    """The positional words of the `git push` arguments `args` (the repository, then the
    refspecs), with each option's value skipped. A word that may abbreviate an option taking a
    value skips the next word too: a misread can only leave fewer refspecs, which asks."""
    positional, i = [], 0
    while i < len(args):
        word = args[i]
        i += 1
        if word == "--":
            return positional + list(args[i:])
        if word.startswith("--"):
            name, eq, _ = word.partition("=")
            if not eq and len(name) > 2 and any(o.startswith(name) for o in _PUSH_VALUE_OPTIONS):
                i += 1
        elif word.startswith("-") and len(word) > 1:
            if word.find("o") == len(word) - 1:  # `-o <option>`, also after flags: `-uo x`
                i += 1
        else:
            positional.append(word)
    return positional


def _glob_rules(destination, config):
    """The rules a glob destination can meet: a glob counts as naming a ref when its literal
    prefix (the text before its `*`) is a prefix of that ref, or that ref of it; an empty
    prefix names every ref."""
    prefix = destination[:destination.index("*")]
    rules = []
    if (any(ref.startswith(prefix) or prefix.startswith(ref) for ref in _TAG_PREFIXES)
            or _RELEASE_NAME_START.match(prefix)):
        rules.append(_TAG_PUSH_RULE)
    if any(ref.startswith(prefix) for ref in _DEV_MAIN_DESTINATIONS):
        rules.append(_DEV_MAIN_PUSH_RULE)
    bots = [ref for name in bot_branch_prefixes(config)
            for ref in (name, "heads/" + name, "refs/heads/" + name)]
    if any(ref.startswith(prefix) or prefix.startswith(ref) for ref in bots):
        rules.append(_bot_branch_rules(config)[0])
    return rules


def _push_decision(words, config):
    """The Decision for the destinations the push rules cannot read in the `git push` command
    `words` (global options kept): none named, one from a variable or a substitution (which
    leaves an empty word, or an empty destination), a glob (_glob_rules), and a source from a
    variable or a substitution, which deletes the destination when it is empty (#462); a
    substitution leaves an empty source, which the remote delete rule reads. `git http-push`
    is read the same way, its URL standing where the repository does (#462). Allow for every
    other command, and for `-h` or `--help`, which push nothing. It reads the words, not the
    segment, so a chain's segments are not written out for it (#375)."""
    decision = Decision("allow")
    if not words or words[0] != "git" or not {"push", "http-push"} & set(words):
        return decision
    words = _strip_globals(_git_words(words))[0]
    if words[1:2] not in (["push"], ["http-push"]) or "-h" in words or "--help" in words:
        return decision
    refspecs = _push_positionals(words[2:])[1:]
    if not refspecs:
        return Decision("ask", UNNAMED_PUSH_REASON)
    for refspec in refspecs:
        destination = refspec[refspec.startswith("+"):].rpartition(":")[2]
        if (not destination or _unreadable_text(destination)
                or (":" not in refspec and destination.upper() in _UNNAMED_SOURCES)):
            decision = _stricter(decision, Decision("ask", UNNAMED_PUSH_REASON))
        elif "*" in destination:
            for rule in _glob_rules(destination, config):
                decision = _stricter(decision, Decision(rule.action, rule.reason))
        source, colon, _ = refspec[refspec.startswith("+"):].rpartition(":")
        if colon and _unreadable_text(source):  # an empty source deletes the destination
            decision = _stricter(decision, Decision("ask", _REMOTE_DELETE_RULE.reason))
    return decision


# `scripts/agents_clean.py --remote --delete` deletes remote ticket heads with pushes from its
# own process, which the push rules never see (#1317): it is a remote ref delete
# (template ADR 0046), so the main session is asked, the prompt being the maintainer's
# approval for that batch, and a subagent is denied. The script is any word whose last path part is its file, or
# its module (`-m scripts.agents_clean`, `-mscripts.agents_clean`), in any case, as a
# case-insensitive file system opens it; `--delete` is any later word argparse reads as it,
# a unique prefix (`--d` and longer) with or without a value. The other options, their order,
# and the wrappers and runners before the script do not matter. Every route to the script
# counts as for agent_records.py --record-stop (_GatedScript, second review of #1474).
_JANITOR_SCRIPT = re.compile(r"(?:.*/)?agents_clean\.py", re.IGNORECASE)
_JANITOR_MODULE = re.compile(r"(?:[\w.]*\.)?agents_clean", re.IGNORECASE)
_JANITOR_DELETE = re.compile(r"--d(?:e(?:l(?:e(?:te?)?)?)?)?(?:=.*)?", re.DOTALL)
JANITOR_DELETE_REASON = (
    "scripts/agents_clean.py --remote --delete deletes remote branches, a remote ref delete "
    "(template ADR 0046): the main session asks the maintainer, whose confirmation approves "
    "that batch, and a subagent never runs it; a subagent lists the heads with --remote, "
    "which deletes nothing (AGENTS.md: Human-in-the-Loop Gates).")


def _janitor_remote_delete(c, data=False):
    """Whether the command `c` may run scripts/agents_clean.py with `--delete` (#1317): the
    script (_JANITOR_SCRIPT, or its module, _JANITOR_MODULE) as the program or as python's
    script, module, or code, then a later word argparse reads as `--delete` (_JANITOR_DELETE).
    `--delete` needs `--remote`, so it alone decides. It is judged as _runs_gated_script
    judges agent_records.py --record-stop (#1131, second review of #1474): a later word the
    policy cannot read, or one a runner gives the command at run time (an `xargs` that
    appends what it reads, a placeholder `xargs -I`, `find -exec`, or `parallel` fills in),
    fails closed; so does a script word it cannot read (a glob, an expansion, a placeholder)
    given `--delete`, `uv run`, `python -m runpy`, the script on stdin, python code that
    names it, and a copy of it under another name. A word that only names the script, as a
    search's pattern, is no run of it. With `data`, the text of the python program `c`
    runs is data (`_janitor_data_programs`, #1861), and only its other words are read."""
    return _runs_gated_script(c, _JANITOR_GATE, data)


_JANITOR_NAME = re.compile(r"agents_clean", re.IGNORECASE)


def _janitor_named(command):
    """Whether the line `command` holds the janitor script's name, as typed or once its
    quotes are gone (`_gate_text`), glued to other text or not (`r"agents_clean`): the
    cheap test before the line is read for the data and the floor of #1861."""
    return bool(_JANITOR_NAME.search(command) or _JANITOR_NAME.search(_gate_text(command)))


# A word of the line's text (`_gate_text`) that argparse reads as the janitor's `--delete`.
_JANITOR_DELETE_WORD = re.compile(r"(?<![\w-])--d(?:e(?:l(?:e(?:te?)?)?)?)?(?![\w-])")


def _janitor_text_delete(command, commands):
    """Whether the line `command` may run text that names the janitor script with its
    delete option (#1890, #1861 AC7; template ADR 0070, the one class its amendment turns
    from allow to deny), as a floor over the whole line, the reading `_launch_line_start`
    gives the launcher: the line, as typed or once its quotes and backslashes are gone
    (`_gate_text`), names the script or its module and holds a word argparse reads as
    `--delete` (`_JANITOR_DELETE_WORD`), anywhere in it: in a word, a quoted argument, a
    heredoc body, or a here-string.

    Such a line is denied unless it is one of two shapes, on which the policy lists every
    program and reads what each writes:

    - a text line (`_launch_text_line`): bare text programs, `mkdir`, `tee`, an inert sed,
      a bare python on a quoted heredoc whose program is inert, and the bystanders of
      `_launch_bystander`. Each sed of it also has every option before its first operand
      (`_launch_sed_options_first`), since the text line's test reads no script that
      stands after it (`sed -n 1p f -e '1e ...'`). And a line that holds a python or a
      `git commit` writes only documents (`_launch_text_line_writes_code`): the python
      imports from the current directory and the commit runs hooks, so module text
      written to `shlex.py` beside an `import shlex` would run;
    - a line of inert programs (`_launch_inert_line`): text programs, an inert awk, and a
      `python3 -c` program that passes `_launch_inert_python` and writes only documents
      (`_launch_python_data_writes`), since it may import what it wrote itself.

    Neither shape is a proof that the line runs no text: the inert test rests on the
    standard library and on the files already there, so a module an earlier line wrote,
    or one that shadows a standard module in the current directory, is imported unread.

    Every other line is denied, whatever its other program is: a shell, an interpreter,
    an editor, a module runner, a runner or a wrapper, a script, a git or gh subcommand
    that carries no message, a sed or awk that is not inert, a program the policy does
    not list. That includes a line that runs the janitor script without the option beside
    a word that spells it (`... --remote | grep -v -- --delete`). The floor reads the name
    and the option as typed: text the shell or a program computes (a name joined from
    parts, a variable, a `printf` escape, an ANSI-C quoted escape, a glob in the script's
    name inside text a shell reads) is not read, as on the base. A subagent's line only:
    the main session keeps its decision."""
    text = _gate_text(command)
    if not ((_JANITOR_GATE.code.search(text) or _JANITOR_GATE.code.search(command))
            and (_JANITOR_DELETE_WORD.search(text) or _JANITOR_DELETE_WORD.search(command))):
        return False
    commands = _launch_coprocs(commands)
    if _launch_text_line(command, commands):
        return _launch_text_line_writes_code(command, commands) or not all(
            _launch_sed_options_first(list(c.words), _launch_sed_scripts(c.words))
            for c in commands if c.words and c.words[0] == "sed")
    return _launch_inert_line(command, _launch_inert_python) is None


def _gated_script_opened(code, gate):
    """Whether the python program `code` names the script of `gate` in a literal it opens
    (#1861): an argument of a call of `_LAUNCH_INERT_PATH_CALLS` (`open`, `Path`, a
    one-argument `replace`, a `copy` with an argument), which is every path an inert
    program can open. A program the policy cannot parse counts."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return True
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(
            node.func, "attr", None)
        arguments = list(node.args) + [keyword.value for keyword in node.keywords]
        if (name not in _LAUNCH_INERT_PATH_CALLS or name == "copy" and not arguments
                or name == "replace" and len(node.args) >= 2):
            continue
        for argument in arguments:
            value = getattr(argument, "value", None)
            if isinstance(value, bytes):
                value = value.decode("latin-1")
            if isinstance(value, str) and gate.code.search(value):
                return True
    return False


def _janitor_data_programs(command, commands):
    """The texts of the python commands of the line `command` whose program is data to the
    remote-delete rule, though it names the janitor script (#1861, template ADR 0070,
    Classes added with ticket 104.3). No command of the line can run that text:

    - on a line of inert programs (`_launch_inert_line`), a `python3 -c` program that
      passes `_launch_inert_python`, and that writes no file (`_launch_python_read_only`)
      when it opens the script (`_gated_script_opened`): it then prints the script, as
      `cat` may, and its output reaches no file. One that opens the script and writes a
      file is a copy under another name (`_copies_gated_script`), and is no data. Nor is
      any program of a line on which one writes a file and a word outside the programs
      names the script: the writer may write what that command feeds it
      (`cat <script> | python3 -c '...write(sys.stdin.read())'`, review of PR #1894);
    - on a text line (`_launch_text_line`), the program of a bare `python3 -` read from
      one quoted heredoc (`_launch_inert_programs`) that opens no path naming the script,
      since a text line may write that program's output to a file.

    The words after such a program stay read (`_runs_gated_script`). Two heredoc commands
    typed alike are told apart by their bodies: every command of the line with such a text
    reads one body, which passes both tests, or none of them is data. A heredoc program
    that writes a file is the only python of its line, as on a line of inert programs:
    the current directory is first on `sys.path`, so another could import what it wrote.

    So could the program itself, and a python could import what a text program of its
    line wrote (second review of PR #1894). On both shapes a program is data only while
    the line writes nothing a python may import or run: a program writes documents alone
    (`_launch_python_data_writes`, which `_launch_inert_line` applies), and a text line
    with a python writes documents alone (`_launch_text_line_writes_code`)."""
    gate = _JANITOR_GATE
    if _launch_text_line(command, commands):
        if _launch_text_line_writes_code(command, commands):
            return frozenset()
        heredocs = {}
        segments = _split(command, False, heredocs, {})[0]
        programs = _launch_inert_programs(segments, heredocs)
        bodies = [heredocs[index][0] if len(heredocs.get(index) or ()) == 1 else None
                  for index, segment in enumerate(segments) if segment in programs]
        if not all(isinstance(body, str) and _launch_inert_python(body)
                   and not _gated_script_opened(body, gate) for body in bodies):
            return frozenset()
        pythons = [c for c in commands
                   if c.words and _LAUNCH_PYTHON.fullmatch(os.path.basename(c.words[0]))]
        if len(pythons) > 1 and not all(map(_launch_python_read_only, bodies)):
            return frozenset()
        return frozenset(c.raw for c in pythons if c.raw in programs
                         and _LAUNCH_INERT_PYTHONS.fullmatch(c.words[0]))
    line = _launch_inert_line(command, lambda code: _launch_inert_python(code) and (
        _launch_python_read_only(code) or not _gated_script_opened(code, gate)))
    pythons = [(c, words[data]) for c, words, data in line or ()
               if data is not None and _LAUNCH_PYTHON.fullmatch(words[0])]
    rest = "\n".join(" ".join(word for i, word in enumerate(words) if i != data)
                     for _, words, data in line or ())
    if _JANITOR_NAME.search(rest) and not all(
            _launch_python_read_only(code) for _, code in pythons):
        return frozenset()
    return frozenset(c.raw for c, _ in pythons)


def load_project_policy(path=PROJECT_POLICY_FILE):
    """The project's policy module, or None when the project has none. A broken file raises."""
    path = Path(path)
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location("project_policy", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _project_rules(project):
    rules = tuple(getattr(project, "RULES", ()) or ())
    for rule in rules:
        if not isinstance(rule, Rule) or rule.action not in ("deny", "ask"):
            raise ValueError(f"project_policy RULES may only deny or ask: {rule!r}")
        for field in ("assignments", "globals"):
            value = getattr(rule, field)
            if value is None:
                continue
            if not isinstance(value, str):
                raise ValueError(f"project_policy rule {field} must be a regex: {rule!r}")
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"project_policy rule {field}: {exc}: {rule!r}") from exc
    return rules


def _assigns(rule, command):
    """True when `rule` has no `assignments` field, or it matches one of the leading
    assignments of `command` (template ADR 0048), and when it has no `globals` field, or the
    command carries global options whose text it matches (#1626)."""
    if rule.globals is not None:
        found = command.globals
        if not found or not re.search(rule.globals, _joined(found)):
            return False
    return rule.assignments is None or any(
        re.search(rule.assignments, word) for word in command.assignments)


def _declares_globals(exempt):
    """True when the project's `exempt` takes a `globals` argument by keyword: a parameter of
    that name, or `**kwargs` (#1626). A callable whose signature cannot be read takes none."""
    try:
        parameters = inspect.signature(exempt).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.kind is p.VAR_KEYWORD or (p.name == "globals" and p.kind in (
        p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)) for p in parameters)


def _exempts(exempt, declared, rule_id, command, config):
    """Whether the project's `exempt` clears `command` from the rule `rule_id`. An `exempt`
    that declares `globals` (_declares_globals) receives the command's global options; one
    that does not is not asked about a command that carries any, which it cannot see, so the
    rule's decision stands (#1626)."""
    if declared:
        return exempt(rule_id, command.segment, config, globals=command.globals)
    return not command.globals and exempt(rule_id, command.segment, config)


def load_config(path=CONFIG_FILE):
    """Return the parsed config, or {} when the file does not exist. Invalid JSON raises."""
    path = Path(path)
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def project_rules(config):
    """Deny rules from config["forbidden_patterns"]: "regex" or ["regex", "reason"]."""
    rules = []
    for entry in config.get("forbidden_patterns", []):
        if isinstance(entry, str):
            rules.append(Rule("deny", entry, "Blocked by project-specific forbidden pattern."))
        elif isinstance(entry, (list, tuple)) and len(entry) == 2:
            rules.append(Rule("deny", entry[0], entry[1]))
        else:
            raise ValueError(f"Invalid forbidden_patterns entry: {entry!r}")
    return rules


# ---- Option rules for project_policy.py (#422, template ADR 0034) ---------------------------
_OPTION_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_PROGRAM_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]*\Z")
# What stands before an option the rules see: the start of a word (after a space, or the quote
# that shlex.quote puts around a word with a space or a `$` in it), or a `=` or `,` inside a
# word, where a value carries flags for another program (`-gcflags=all=-o=x`, `-ldflags=-X=a,-o`),
# or a literal `"` in such a value, which go strips as it splits it (`-gcflags=all=\"-o=x\"`).
_OPTION_START = r"(?:(?<=[\s'\"=,]))"
# What ends an option's name: its `=value`, the end of the word, a `,` in a value, or a quote.
_OPTION_END = r"(?=[=\s'\",]|$)"


def option_rules(program, flags, reason, *, subcommands=(), aliases=(), short=False,
                 abbreviations=False, action="deny", rule_id="option-rules"):
    """The rules that deny (or ask for) `program` with any option in `flags`, in every spelling
    its command line accepts, for a project's `.agents/policy/project_policy.py` RULES (#422,
    template ADR 0034). Pair them with a `review_commands` entry ending in `*` whose program
    has options that run another program or write a file, after auditing the program's whole
    flag list, hidden flags included.

    `flags` are option names without dashes (`"exec"`, `"o"`). Each is matched with one or two
    dashes (`-exec`, `--exec`), alone or with `=value` (the separate value needs nothing: the
    option word is the same), after any alias prefix in `aliases` (`"test."` for go test's
    `-test.exec`), in any word of the command: after an operand or `--`, as another option's
    separate value (`-run -exec`), and inside another option's value after `=` or `,`
    (`-gcflags=all=-o=x`). Quotes and escapes do not hide an option, since rules match the
    normalized segment (`"-exec"`, `-e""xec`, `\\-exec`, `$'\\x2dexec'` all read `-exec`), and a
    dash word whose name holds an expansion (`-$X`, `--$(cmd)`) counts, since it can spell
    one. With `short`, a one-letter flag is matched in a group of short options and with an
    attached value too (`-vo`, `-ofile`), as getopt reads them; with `abbreviations`, every
    prefix of a longer flag after `--` counts (`--out` for `--output`), as getopt_long accepts
    a unique one. The rules over-match by design: a word that only looks like the option, such
    as another option's value, is denied too, because a rule that has to know which options
    take a value is a bypass whenever its table is wrong.

    `program` is the basename the segment starts with (wrappers, assignments, and the path are
    stripped from it); with `subcommands` (`["test", "vet"]`, or `"mod tidy"` for two words),
    only those count, wherever they stand after the program (`go -C dir test`). `action` is
    "deny" or "ask"; `reason` is the text the denial gives. Returns a tuple of Rule, so calls
    add up (`RULES = option_rules(...) + option_rules(...)`). Raises ValueError on a malformed
    argument, so a typo never builds a rule that matches nothing."""
    if not isinstance(program, str) or not _PROGRAM_NAME.match(program):
        raise ValueError(f"option_rules: program must be a basename: {program!r}")
    if isinstance(flags, str) or not flags or not all(
            isinstance(flag, str) and _OPTION_NAME.match(flag) for flag in flags):
        raise ValueError(f"option_rules: flags must be option names without dashes: {flags!r}")
    if isinstance(aliases, str) or not all(
            isinstance(alias, str) and _OPTION_NAME.match(alias) for alias in aliases):
        raise ValueError(f"option_rules: aliases must be prefixes without dashes: {aliases!r}")
    if isinstance(subcommands, str) or not all(
            isinstance(sub, str) and sub.split() and all(map(_PROGRAM_NAME.match, sub.split()))
            for sub in subcommands):
        raise ValueError(f"option_rules: subcommands must be words: {subcommands!r}")
    if action not in ("deny", "ask"):
        raise ValueError(f"option_rules: action must be deny or ask: {action!r}")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("option_rules: reason must be a non-empty string")
    names = [re.escape(flag) for flag in flags]
    alias = "(?:" + "|".join(re.escape(a) for a in aliases) + ")?" if aliases else ""
    spellings = [rf"--?{alias}(?:{'|'.join(sorted(names, key=len, reverse=True))}){_OPTION_END}"]
    if abbreviations:
        prefixes = {flag[:k] for flag in flags if len(flag) > 1 for k in range(1, len(flag))}
        if prefixes:
            spellings.append(rf"--{alias}(?:{'|'.join(map(re.escape, sorted(prefixes)))})"
                             rf"{_OPTION_END}")
    letters = [flag for flag in flags if len(flag) == 1]
    if short and letters:
        spellings.append(rf"-[A-Za-z0-9]*[{''.join(map(re.escape, letters))}]")
    spellings.append(r"--?[A-Za-z0-9._-]*[$`]")  # a name the shell builds: `-$X`, `--$(cmd)`
    start = rf"\A{re.escape(program)}(?=\s|\Z)"
    if subcommands:
        words = "|".join(r"\s+".join(map(re.escape, sub.split())) for sub in subcommands)
        start += rf"(?:\s.*?)?\s(?:{words})(?=\s|\Z)"
    pattern = rf"(?s){start}.*?{_OPTION_START}(?:{'|'.join(spellings)})"
    return (Rule(action, pattern, reason, rule_id),)


# The generated skill mirror is the one directory that may be staged whole (AGENTS.md §8).
GENERATED_MIRROR = ".claude/skills"
DIRECTORY_STAGING_REASON = (
    "Directory-level staging is prohibited; stage exact files (AGENTS.md: Commit Standards).")


# Subagents never send signals (#444, template ADR 0040): `pkill -f` and `killall` match by
# name or command line and can stop another session's processes, and a subagent ends with no
# running children, so it has none to stop. The main session keeps its decision.
_SIGNAL_COMMANDS = frozenset({"kill", "pkill", "killall", "killall5", "skill"})
SIGNAL_REASON = (
    "The {} agent may not run {}: a subagent never stops processes, since a kill by name or "
    "pattern can stop another session's work. Run each gate in the foreground until it ends, "
    "and report anything still running to the Lead (template ADR 0040).")
# Privilege runners that `_WRAPPERS` does not unwrap: a signal command among their words is one.
# `doas` is unwrapped there too (#512); it stays here for a form the unwrapping does not read.
_PRIVILEGE_RUNNERS = frozenset({"doas", "run0", "pkexec"})

# Only the main session records a Lead stop (#1035): `agent_records.py --record-stop` writes a
# `lead_stop` record that names no caller, so a subagent could mark another agent stopped.
# The script is matched by file name in any directory, without regard to case, so a copy in
# a temporary directory is judged as the original; an option prefix argparse accepts counts.
_RECORD_STOP_SCRIPT = re.compile(r"(?:.*/)?agent_records\.py", re.IGNORECASE)
_RECORD_STOP_MODULE = re.compile(r"(?:[\w.]*\.)?agent_records", re.IGNORECASE)
_RECORD_STOP_OPTION = re.compile(r"--rec(?:o(?:r(?:d(?:-(?:s(?:t(?:op?)?)?)?)?)?)?)?(?:=.*)?",
                                 re.DOTALL)
RECORD_STOP_REASON = (
    "The {} agent may not run agent_records.py --record-stop, by any route (runpy, python "
    "code that names it, a copy or link under another name, find -exec, uv run): only the "
    "main session records a Lead stop, which names no caller, so a subagent could mark "
    "another agent stopped (#1035, #1131). Report the session to stop to the Lead instead.")
# Every route to the script, not only its name (#1131): python code (`-c`, a heredoc, a
# here-string) that names the script or module can call its record functions with no option,
# so naming it is enough; the records file, agent_records.jsonl, is data, not the script.
_RECORD_STOP_CODE = re.compile(r"(?<!\w)agent_records(?!\w|\.jsonl)", re.IGNORECASE)
# Programs that copy or link a source under the name their last operand gives, and programs
# whose output is a file's text, so a redirection of it is a copy: a copy under another name
# is a script the name rule no longer matches.
_RECORD_STOP_COPIERS = frozenset({"cp", "ln", "link", "install", "mv", "rsync", "scp", "ditto"})
# The options of a copier that take the next word as their value, so it is no operand.
_RECORD_STOP_COPY_VALUES = {
    "install": (("-m", "-o", "-g", "-S"), ("--mode", "--owner", "--group", "--suffix")),
    "rsync": (("-e",), ("--rsh",)),
    "scp": (("-c", "-F", "-i", "-J", "-l", "-o", "-P", "-S"), ()),
}
_RECORD_STOP_READERS = frozenset({"cat", "head", "tail"})
_RECORD_STOP_DEVICES = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"})


# The options of agent_records.py that take the next word as their value (its argparse
# parser): an expansion in their value, quoted, is that value and never --record-stop.
_RECORD_STOP_VALUE_OPTIONS = ("--sprint", "--since", "--top", "--format", "--file", "--tasks",
                              "--role", "--reason")


@dataclass(frozen=True)
class _GatedScript:
    """A script that one option of it makes a gate, judged by every route that runs it
    (#1131): its `file` name, its path (`script`, any directory, any case) and `module`
    patterns, the gated `option` in full (`option_name`) and the pattern of the prefixes
    argparse accepts (`option_pattern`), the options that take the next word as their value
    (`value_options`), the pattern of python code that names it (`code`), and the text a
    line must hold before the policy reads it for the gate (`mention`, see _gate_unnamed)."""
    file: str
    script: re.Pattern
    module: re.Pattern
    option_name: str
    option_pattern: re.Pattern
    value_options: tuple
    code: re.Pattern
    mention: re.Pattern


# What a line must hold, once _gate_text has read it, before _runs_gated_script can find the
# gate in it (#1475): the script's file or module name, which every name rule, python code
# rule, and copy rule needs, or the shortest prefix of the gated option argparse accepts,
# which python code or stdin given the option needs. Case is ignored as the name rules
# ignore it, so a case fold (the long s for `s`) counts too.
_RECORD_STOP_GATE = _GatedScript(
    "agent_records.py", _RECORD_STOP_SCRIPT, _RECORD_STOP_MODULE, "--record-stop",
    _RECORD_STOP_OPTION, _RECORD_STOP_VALUE_OPTIONS, _RECORD_STOP_CODE,
    re.compile(r"agent_records|--rec", re.IGNORECASE))
# scripts/agents_clean.py --remote --delete (#1317): `--sprint` takes a value.
_JANITOR_GATE = _GatedScript(
    "agents_clean.py", _JANITOR_SCRIPT, _JANITOR_MODULE, "--delete", _JANITOR_DELETE,
    ("--sprint",), re.compile(r"(?<!\w)agents_clean(?!\w)", re.IGNORECASE),
    re.compile(r"agents_clean|--d", re.IGNORECASE))
# What makes a word the text of the line does not show (#1475): an expansion or substitution
# (`$`, a backtick), a glob, a brace or find's `{}`, and a runner that adds words at run time
# (`xargs`, `parallel`). A line that holds one takes the full reading.
_GATE_UNREAD_TEXT = re.compile(r"[$`*?\[{]|xargs|parallel", re.IGNORECASE)


def _gate_text(line):
    """The text of `line` as its words hold it, for the cheap checks (#1475): line
    continuations, quotes, and backslashes removed, so a name split by them (`agent_rec''ords`,
    `agent\\_records`) reads whole. Removing them only joins text, so it never hides a name
    a word holds; heredocs and here-strings are part of the line."""
    return re.sub(r"['\"\\]", "", line.replace("\\\n", ""))


def _gate_unnamed(line, gate):
    """True when no command of `line` can run the script of `gate` (_GatedScript), by any
    route _runs_gated_script judges, so the line need not be read for it (#1475): its text
    (_gate_text) names neither the script nor its module, nor a prefix of the gated option
    (`gate.mention`), and holds no word the policy cannot read and no runner that adds words
    at run time (_GATE_UNREAD_TEXT). Each route of _runs_gated_script needs one of those: a
    script or module name, python code or a copy that names the script, or the gated option
    after code, stdin, or a script it cannot read. One check reads the line once, where
    _runs_gated_script reads every command, so a chain of runners costs it no more than its
    length. A line it does not clear takes the full reading."""
    text = _gate_text(line)
    return not (gate.mention.search(text) or _GATE_UNREAD_TEXT.search(text))


def _gated_value_option(word, gate):
    """True when the option name in `word` is one of `gate`'s value options or a prefix
    argparse may read as one, and never a prefix of its gated option."""
    name = word.partition("=")[0]
    return (len(name) > 2 and name.startswith("--") and not gate.option_name.startswith(name)
            and not _LAUNCH_UNREAD_WORD.search(name)
            and any(option.startswith(name) for option in gate.value_options))


def _records_stop(c):
    """True when the command `c` runs agent_records.py with `--record-stop` (#1035, #1131),
    by any route _runs_gated_script judges."""
    return _runs_gated_script(c, _RECORD_STOP_GATE)


def _runs_gated_script(c, gate, data=False):
    """True when the command `c` runs the script of `gate` (_GatedScript), directly, as a
    python script, or as a `-m` module, with its gated option or a prefix of it that argparse
    accepts (#1035). A word the policy cannot read after the script may be that option, as on
    a gated line (#1027): words a runner appends (`xargs`) or fills in (its replacement
    string), and a word that holds an expansion, unless it is the quoted value of another
    option (review of #1114).

    Every other route counts too (#1131): `uv run` of the script or module, `python -m runpy`
    of the module, python code or stdin that names it (`gate.code`) or reads the script,
    a script the policy cannot read (find's `{}`, an expansion, a glob) given the gated
    option, and a copy or link of the script under another name (_copies_gated_script).
    Redirections are no words of the command (_launch_argv).

    With `data`, the caller has read the python program of `c` as text no command of the
    line can run (`_janitor_data_programs`, #1861): naming the script in it is no run, and
    every other route, the gated option among the words after it included, counts as
    before."""
    words, _, redirections = _launch_argv(c.words)
    if not words:
        return False
    name = os.path.basename(words[0])
    if name in _RECORD_STOP_COPIERS or name in _RECORD_STOP_READERS or name == "git":
        return _copies_gated_script(gate, name, words, redirections)
    if name == "uv":
        words = _uv_run_words(words, gate.script)
        if not words:
            return False
        name = os.path.basename(words[0])
    appends, placeholders = _merged_slots(_run_time_slots(c.prefix), c.fed)
    if gate.script.fullmatch(words[0]):
        operand = 0
    elif _LAUNCH_PYTHON.fullmatch(name):
        found = _python_operand(words)
        if found is None:
            return False
        operand, mode, target = found
        after = operand + 1
        if mode == "module" and target == "runpy" and operand + 1 < len(words):
            operand, target = operand + 1, words[operand + 1]  # `python -m runpy <module>`
        if mode in ("code", "stdin"):
            code = [target] if mode == "code" else []
            code += [text for text in c.heredocs or () if isinstance(text, str)]
            code += _herestring_snippets(list(c.words))
            if not data and any(gate.code.search(text) for text in code):
                return True
            if not (mode == "stdin" and any(
                    re.fullmatch(r"0?<", operator)
                    and _launch_glob_names(os.path.basename(source), gate.file)
                    for operator, source in redirections)):
                return _gated_option_after(words, operand, gate)
        elif not (gate.module if mode == "module" else gate.script).fullmatch(target):
            if (_gated_script_unread(target, placeholders)
                    and _gated_option_after(words, operand, gate)):
                return True
            # A module that runs a script or a module it is handed (`-m trace`, `-m
            # cProfile`, `-m pdb`, `-m timeit`, `-m coverage run`): the policy lists no
            # such module, so any module handed the script, its module, or a word it
            # cannot read, with the gated option after it, is the run of it (#1892).
            handed = [k for k in range(after, len(words)) if mode == "module" and (
                gate.script.fullmatch(words[k]) or gate.module.fullmatch(words[k])
                or _gated_script_unread(words[k], placeholders))]
            if not handed:
                return False
            if not (gate.script.fullmatch(words[handed[0]])
                    or gate.module.fullmatch(words[handed[0]])):
                return any(_gated_option_after(words, k, gate) for k in handed)
            operand = handed[0]
    elif _gated_script_unread(words[0], placeholders):
        return _gated_option_after(words, 0, gate)
    else:
        return False
    if appends:
        return True
    shapes = None
    k = operand + 1
    while k < len(words):
        word = words[k]
        if gate.option_pattern.fullmatch(word):
            return True
        if _gated_value_option(word, gate):
            value = k if "=" in word else k + 1
            if value < len(words):
                shapes = shapes or _git_typed_shapes(c)
                if (_GIT_SPLIT_VALUE.search(shapes[value])
                        or any(p in words[value] for p in placeholders)):
                    return True
            k = value + 1
            continue
        if _LAUNCH_UNREAD_WORD.search(word) or any(p in word for p in placeholders):
            return True
        k += 1
    return False


def _gated_option_after(words, operand, gate):
    """True when a word after `words[operand]` is the gated option of `gate` or a prefix
    argparse accepts."""
    return any(gate.option_pattern.fullmatch(word) for word in words[operand + 1:])


def _gated_script_unread(word, placeholders):
    """True when the policy cannot read the script `word` names: it holds an expansion or a
    glob, or a runner fills it in (find's `{}`, an `xargs -I` string) (#1131)."""
    return bool(_LAUNCH_UNREAD_WORD.search(word)) or any(p in word for p in placeholders)


def _uv_run_words(words, script):
    """The command `uv run` runs, as the gated-script rule reads it (#1131): the words from
    the first one after `run` that is a python or a script the pattern `script` matches, so
    uv's own options and their values are passed over, and its `-m` or `--module` read as
    `python -m <module>`; None when `words` is no `uv run` or holds none of them."""
    if "run" not in words[1:]:
        return None
    for k in range(words.index("run", 1) + 1, len(words)):
        word = words[k]
        if word in ("-m", "--module") and k + 1 < len(words):
            return ["python", "-m"] + words[k + 1:]
        if word.startswith("--module="):
            return ["python", "-m", word.partition("=")[2]] + words[k + 1:]
        if (script.fullmatch(word)
                or _LAUNCH_PYTHON.fullmatch(os.path.basename(word))):
            return words[k:]
    return None


def _keeps_script_name(target, script):
    """True when a copy written to `target` keeps the script's name: a directory written as
    one (a trailing `/`, `.`, `..`), a path the pattern `script` matches, or a device."""
    return (target.endswith("/") or os.path.basename(target) in (".", "..")
            or bool(script.fullmatch(target)) or target in _RECORD_STOP_DEVICES)


def _copies_gated_script(gate, name, words, redirections):
    """True when the command `words` (its _launch_argv, program `name`) copies or links the
    script of `gate` under another name, which the name rule would no longer match (#1131):
    a copier (_RECORD_STOP_COPIERS) with one source and a target that does not keep the name,
    or a reader (`cat`, `head`, `tail`, `git show` or `git cat-file` of `<rev>:<path>`) whose
    output is redirected to such a target. Several sources, or `-t`, write into a directory,
    which keeps each name; a target the policy cannot read does not keep it."""
    if name in _RECORD_STOP_COPIERS:
        short, long = _RECORD_STOP_COPY_VALUES.get(name, ((), ()))
        _, operands = _launch_option_values(words[1:], short, long)
        directories, operands = _launch_option_values(operands, ("-t",),
                                                      ("--target-directory",))
        if directories or len(operands) != 2:
            return False
        sources, targets = operands[:1], operands[1:]
    else:
        if name == "git":
            if not {"show", "cat-file"} & set(words[1:]):
                return False
            sources = [word.partition(":")[2] for word in words[1:] if ":" in word]
        else:
            sources = words[1:]
        targets = []
        for operator, target in redirections:
            fd = re.match(r"\d*", operator).group()
            if fd in ("", "1") and operator[len(fd):] in (">", ">>", ">|", "&>", "&>>"):
                targets.append(target)
    return (any(_launch_glob_names(os.path.basename(source), gate.file) for source in sources)
            and any(not _keeps_script_name(target, gate.script) for target in targets))


def _python_operand(words):
    """`(index, mode, name)` for what a python command runs: the index of the word that holds
    it, and "script" with the script path, "module" with the module name, "code" with the
    `-c` code, or "stdin" with "" (the index of `-`, or of the last word when there is no
    operand); None for `-c` or `-m` without its value. Its options are read as
    _launch_python_mode reads them."""
    k = 1
    while k < len(words):
        word = words[k]
        if word == "--":
            k += 1
            break
        if not word.startswith("-") or word == "-":
            break
        if word.startswith("--"):
            k += 2 if word == "--check-hash-based-pycs" else 1
            continue
        for i, flag in enumerate(word[1:], 1):
            if flag in "cm":
                mode = "code" if flag == "c" else "module"
                if word[i + 1:]:
                    return k, mode, word[i + 1:]
                return (k + 1, mode, words[k + 1]) if k + 1 < len(words) else None
            if flag in "WX":
                k += i == len(word) - 1
                break
        k += 1
    if k >= len(words):
        return len(words) - 1, "stdin", ""
    if words[k] in _LAUNCH_STDIN:
        return k, "stdin", ""
    return k, "script", words[k]


# Seconds an adapter gives `evaluate` (evaluate_in_time). It stays well under each runtime's
# hook timeout (10 s in .claude/settings.json and .agents/hooks.json): a hook that runs past
# its timeout does not block the command, so the adapter must answer first.
EVALUATION_BUDGET = 3.0
TOO_COMPLEX_REASON = (
    "The command is too complex for the policy to judge in time; split it into simpler "
    "commands (template ADR 0014).")
# A line that ends with a quote or a construct still open (see _Reading): the main session is
# asked, and a subagent denied.
OPEN_LINE_REASON = (
    "The command ends with a quote or a construct (`${...}`, `$[...]`, `((...))`, an extglob "
    "group, `$(...)`) still open, as the policy reads it, so it cannot tell which commands "
    "the shell runs; close it, or split the command into simpler ones (#974).")
# A line with a construct the policy may read otherwise than bash, and a program a deny or
# ask rule judges (the shared guard, see _unmodelled): the main session is asked, and a
# subagent denied.
UNMODELLED_REASON = (
    "The command holds a construct the policy may read otherwise than the shell does ({}: "
    "an operator inside `${{...}}`, `$[...]` or an extglob group, a quote inside a "
    "double-quoted `${{...}}`, or a heredoc or comment inside `$(...)`), with a program a "
    "deny or ask rule judges, so it cannot tell which words that program gets; write the "
    "construct out of the line, or split the command into simpler ones (#1058).")
_WORKER_STACK = 64 * 1024 * 1024


def evaluate_in_time(*args, **kwargs):
    """`evaluate(*args, **kwargs)`, or a deny when it takes longer than EVALUATION_BUDGET.

    An error inside `evaluate` is raised here, so the adapter fails closed on it. The worker
    thread is a daemon: the adapter exits without waiting for an evaluation it gave up on.
    """
    result = {}

    def run():
        try:
            result["decision"] = evaluate(*args, **kwargs)
        except BaseException as exc:  # handed to the caller, which fails closed
            result["error"] = exc

    # A worker thread's default stack can be smaller than the main thread's (512 KiB on
    # macOS); give it room for Python's recursion limit, so a deep command raises, not crashes.
    previous = threading.stack_size(_WORKER_STACK)
    try:
        worker = threading.Thread(target=run, name="policy-evaluate", daemon=True)
        worker.start()
    finally:
        threading.stack_size(previous)
    worker.join(EVALUATION_BUDGET)
    if worker.is_alive():
        return Decision("deny", TOO_COMPLEX_REASON)
    if "error" in result:
        raise result["error"]
    return result["decision"]


def evaluate(command, config=None, extra_rules=(), is_directory=None, project=_DEFAULT,
             agent=None, read_file=None, is_script=None, cwd=None):
    """Return the strictest Decision across every command segment in `command`.

    `is_directory(path)` is supplied by the runtime adapter, which knows the command's working
    directory, so this module stays free of I/O. Without it, only the text rules apply.
    `project` is the project's policy module (default: .agents/policy/project_policy.py).
    `agent` is the agent running the command as the runtime reports it (None for the main
    session, or when the runtime does not say). `read_file(path)` returns a file's text, or None,
    for the files a `gh` command posts (`--body-file`, `@file`). `is_script(path)` is True when
    `path`, relative to the command's working directory, a checkout, is a regular file reached
    through no symlink; without it no `review_commands` entry names a repository script
    (template ADR 0021). `cwd` is the command's working directory, used to judge destination
    paths of writes to settings, hooks, and policy, and a subagent's git or gh command that
    would change the main checkout (#1134).
    """
    # Several checks read the words of the same simple command; lex each once (#342).
    previous = (getattr(_lexed, "words", None), getattr(_lexed, "quotings", None),
                getattr(_lexed, "reading", None))
    judge = (command, config, extra_rules, is_directory, project, agent, read_file, is_script,
             cwd)
    try:
        decision = _readings(*judge)
        if names_form(decision.reason):
            # The note marks only a line whose sole objection is the deny that names the form:
            # the line is judged again without it, and any other deny or ask drops the note,
            # so the note never hides another objection (#1229).
            if _readings(*judge, posts=False).action != "allow":
                # Without a form, no other command of the line may run either (#1656).
                reason = decision.reason.rstrip()[:-len(STATED_FORM_NOTE)].rstrip()
                if reason.endswith(_COMPOUND_FORM):
                    reason = reason[:-len(_COMPOUND_FORM)].rstrip()
                return Decision("deny", reason)
        return decision
    finally:
        _lexed.words, _lexed.quotings, _lexed.reading = previous


def _readings(command, config, extra_rules, is_directory, project, agent, read_file, is_script,
              cwd, posts=True):
    """The stricter decision of _evaluate over every reading of the line that evaluate needs;
    `posts` False leaves out the denies that name a stated form (_evaluate)."""
    _lexed.words, _lexed.quotings, _lexed.reading = {}, {}, _Reading(True)
    decision = _evaluate(command, config, extra_rules, is_directory, project, agent,
                         read_file, is_script, cwd, posts)
    first = _lexed.reading
    if first.changed:
        # Following the constructs changed how some text of the line was read: judge it
        # again as the policy read it before #974 and keep the stricter decision, so
        # following them is never less strict (#1026).
        _lexed.words, _lexed.quotings, _lexed.reading = {}, {}, _Reading(False)
        decision = _stricter(decision, _evaluate(
            command, config, extra_rules, is_directory, project, agent, read_file,
            is_script, cwd, posts))
    if first.differs:
        # An operator inside a construct was read as one, which bash keeps in its word,
        # or a substitution ended where bash does not end it: judge the line again as
        # bash reads them, so no word leaves its command and no command hides (#1058).
        _lexed.words, _lexed.quotings, _lexed.reading = {}, {}, _Reading(True, bash=True)
        decision = _stricter(decision, _evaluate(
            command, config, extra_rules, is_directory, project, agent, read_file,
            is_script, cwd, posts))
    return decision


def _evaluate(command, config, extra_rules, is_directory, project, agent, read_file,
              is_script, cwd=None, posts=True):
    """evaluate, with the words of each simple command kept while it runs; `posts` False
    leaves out the denies that name a stated form: a gh body the policy cannot read
    (_readings) and a python heredoc's unread write (#1321)."""
    if config is None:
        config = load_config()
    if project is _DEFAULT:
        project = load_project_policy()
    exempt = getattr(project, "exempt", None)
    declared = exempt is not None and _declares_globals(exempt)
    commands = _line_commands(command)
    decision = Decision("allow")

    if is_directory is not None and any(
            _stages_directory(c.segment, _resolved(is_directory, c.workdir))
            for c in commands if _may_stage(c)):
        decision = _stricter(decision, Decision("deny", DIRECTORY_STAGING_REASON))

    hidden = next((c.hidden for c in commands if c.hidden), None)
    if hidden:
        decision = _stricter(decision, Decision("deny", HIDDEN_COMMAND_REASON.format(hidden)))
    runtime = next((c.runtime for c in commands if c.runtime), None)
    if not runtime and any(c.words[0] == "parallel" for c in commands) and (
            # also a plain assignment: `PARALLEL=x; ...`
            any(_parallel_assignment(command[m.start():])
                for m in _PARALLEL_NAME.finditer(command))
            or any(_any_word(c.prefix, _parallel_assignment_word)
                   or _any_word(c.words, _parallel_assignment_word) for c in commands)):
        runtime = "parallel"  # PARALLEL holds options, PARALLEL_HOME a config (template ADR 0016)
    if runtime:
        decision = _stricter(decision, Decision("ask", RUNTIME_COMMAND_REASON.format(runtime)))
    unread = next((c.unread for c in commands if c.unread), None)
    if not unread and (any(_git_runs(c.words) for c in commands) or (
            ("$(" in command or "`" in command)
            and (any(c.words[0] == "git" for c in commands) or _LISTED_NAME.search(command)))):
        # A substitution inside the command a git subcommand runs, or inside a quoted value of
        # git configuration or a listed variable, leaves an empty string in `commands`, which
        # can still read as a command; the marked parse keeps it (#205, #206).
        unread = next((c.unread for c in _line_commands(command, mark=True) if c.unread), None)
    if not unread and any(c.words[0] in _VARIABLE_CONSUMERS for c in commands) and (
            _INDIRECTION in command or any(
                c.words[0] in _DECLARATIONS and any(map(_UNNAMED_REFERENCE.match, c.words[1:]))
                for c in commands)):
        unread = INDIRECT_REFERENCE
    if unread:
        lowered = unread.lower()
        decision = _stricter(decision, Decision("ask", (
            PUSH_SETTING_REASON if _PUSH_REFSPEC_KEY.match(lowered)
            else UPSTREAM_SETTING_REASON if (unread == UPSTREAM_SETTING
                                             or _UPSTREAM_KEY.match(lowered)
                                             or lowered == _PUSH_DEFAULT_KEY)
            else CONFIG_COMMAND_REASON.format(unread))))

    if agent is not None:
        signal = next((word for c in commands for word in (
            c.words if os.path.basename(c.words[0]) in _PRIVILEGE_RUNNERS else c.words[:1])
            if os.path.basename(word) in _SIGNAL_COMMANDS), None)
        if signal:
            decision = _stricter(decision, Decision("deny", SIGNAL_REASON.format(agent, signal)))
        if not _gate_unnamed(command, _RECORD_STOP_GATE) and any(
                _records_stop(c) for c in commands):
            decision = _stricter(decision, Decision("deny", RECORD_STOP_REASON.format(agent)))

    role_change = _role_variable_change(command)
    if role_change:
        decision = _stricter(decision, Decision(
            "deny", _ROLE_VARIABLE_REASON.format(role_change)))

    if any(os.path.basename(c.words[0]) in ("cursor-agent", "agent") for c in commands):
        action = "deny" if agent is not None else "ask"
        decision = _stricter(decision, Decision(action, _AGENT_HOST_START_REASON
                                                if agent is None
                                                else _AGENT_AGENT_HOST_START_REASON))
    if any(os.path.basename(c.words[0]) == "agy" for c in commands):
        action = "deny" if agent is not None else "ask"
        decision = _stricter(decision, Decision(action, _AGY_START_REASON
                                                if agent is None else _AGENT_AGY_START_REASON))
    if any(_grok_start(c.words) for c in commands):
        action = "deny" if agent is not None else "ask"
        decision = _stricter(decision, Decision(action, _GROK_START_REASON
                                                if agent is None else _AGENT_GROK_START_REASON))
    launch_unread = {}
    launch_start = (_launch_start_kind(command, commands, launch_unread)
                    if agent is not None else None)
    # The unread python write names a stated form, so the second judgement leaves it out
    # as it does the hidden gh body (#1321); every other kind is judged both times.
    if launch_start and (posts or launch_start != "python"):
        decision = _stricter(decision, Decision("deny", _launch_start_reason(
            launch_start, launch_unread.get("code"))))

    outside = refused = wait_bounds = integration = plain = None
    if agent is not None and agent in config.get("read_only_agents", ["reviewer"]):
        denied = next(filter(None, (_read_only_denial(c, read_file) for c in commands)), None)
        if not denied and any(c.words[0] in _ENVIRONMENT_TRIGGERS for c in commands):
            denied = _environment_change(command)
        if denied:
            decision = _stricter(decision, Decision("deny", (
                f"The {agent} agent is read-only: the allowlist of template ADR 0016 judges "
                f"every command it runs and denies this one ({denied}); run only what its "
                f"role definition lists under Commands You May Run, and post with gh pr "
                f"comment or gh pr review --comment (template ADR 0013).")))
        else:
            # A whole-line form behind the bare `time` keyword is judged as the form (#1240).
            timed = _TIMED_LINE.match(command)
            line = command[timed.end():] if timed else command
            if not _whole_line(line, config, is_script):
                wait_bounds = _check_wait_bounds(line)
                # Judged last, so a rule's reason comes first. The second judgement of a
                # line that is one post takes the expansion in its text option as the
                # hidden body's own objection, which names the form, not another (#1800).
                outside = _allowlist_denial(
                    command, None if posts else _sole_post(command, read_file))
                # A denied line that an entry naming a writing script matches names that entry.
                refused = outside and _writing_script_entry(line, config)
                # The integration gate, denied, is told its opt-in (#1770).
                integration = outside and _integration_gate(line, config)
                # A denied line whose first command passes alone names that plain line (#1635).
                plain = outside and _plain_line_note(line, config, is_script)

    for c in commands:
        if c.words[0] != "gh":
            continue
        path = _gh_command(list(c.words[1:]))[0]
        unknown = _gh_unknown(path)
        if unknown:
            decision = _stricter(decision, Decision("deny", (
                f"{unknown}: user aliases and extensions are not allowed through the hook, "
                f"since the policy cannot see what they run; use the built-in command, or ask "
                f"the maintainer to run it with ! (template ADR 0014).")))
        elif tuple(path) in _GH_COMMAND_CHANGES:
            decision = _stricter(decision, Decision("deny" if agent is not None else "ask", (
                f"gh {' '.join(path)} changes what a gh command runs; agents never do, and the "
                f"main session asks the maintainer first (template ADR 0014).")))
        elif _gh_partial(path) and _merged_slots(_run_time_slots(c.prefix), c.fed)[0]:
            # A runner appends the subcommand words the line leaves out (#1083).
            decision = _stricter(decision, Decision(
                "ask" if agent is None else "deny",
                _EXPANDED_SUBCOMMAND_REASON.format("gh", _APPENDED_WORDS)))

    if any(c.words[0] == "gh" for c in commands):
        texts, hidden = _posts(command, read_file)
        if hidden and posts:
            # A line with two such gh commands names no one form to run (#1229), nor does a
            # line that also holds the unread python write, whose form is the file tools: its
            # reason then names both objections, without the note (#1345).
            unread = launch_start == "python"
            note = (f" {STATED_FORM_NOTE}"
                    if not unread and _hidden_posts(command, read_file) == 1 else "")
            # What else on the line may run (#1656): nothing, when its only other commands
            # are the substitutions inside the text this gh command posts (#1800).
            if note and len(commands) > 1 and _sole_post(command, read_file) is None:
                note = f" {_COMPOUND_FORM}{note}"
            reason = (
                f"The policy cannot read the text this gh command posts ({hidden}); post with "
                f"gh pr comment, gh pr review, gh issue comment, or gh pr create or edit, and "
                f"write the body to a file passed as --body-file <literal absolute path>: "
                f"write the file in one command, then run gh in the next, with the literal "
                f"absolute path and no shell variable in any field (template ADR 0014).{note}")
            if unread and decision.reason == _AGENT_PYTHON_UNREAD_WRITE_REASON:
                objection = _AGENT_PYTHON_UNREAD_WRITE_REASON[:-len(STATED_FORM_NOTE)].rstrip()
                decision = Decision("deny", f"{objection} {reason}")
            else:
                decision = _stricter(decision, Decision("deny", reason))
        posted, texts = texts, [_verdict_lines(text) for text in texts]
        bot_rules = _bot_branch_rules(config)
        if bot_rules and "contents" in command and "input" in command:
            # A JSON `--input` names its branch where the bot-branch rule cannot see it (#440).
            names = "|".join(map(re.escape, bot_branch_prefixes(config)))
            if any(re.match(rf"((refs/)?heads/)?({names})", branch)
                   for branch in _input_branches(command, read_file)):
                decision = _stricter(decision, Decision("deny", bot_rules[0].reason))
        if any(MAINTAINER_VERDICT.search(text) for text in texts):
            decision = _stricter(decision, Decision("deny", (
                "A MAINTAINER-VERDICT line no longer counts: the merge helper accepts only a "
                "REVIEW-VERDICT a reviewer agent posted, so start a reviewer, or the maintainer "
                "merges the PR by hand (template ADR 0063).")))
        reviewers = config.get("review_agents", ["reviewer"])
        if (config.get("verdict_provenance", True) is not False and agent not in reviewers
                and any(REVIEW_VERDICT.search(text) for text in texts)):
            decision = _stricter(decision, Decision("deny", (
                f"Only a reviewer agent ({', '.join(reviewers) or 'none configured'}) posts a "
                f"REVIEW-VERDICT line; start one to review the PR (template ADR 0014).")))
        # A reviewer's verdict is judged by its criterion table when it is posted (#1850):
        # its one corrected post is the stated form, named only on a line of one command,
        # whose post gate_on_stop.py can tell (command_key); a reading without the denies that
        # name a form (`posts` False, evaluate) leaves that one out.
        problems = ([found for text in posted for found in verdict_table_problems(text)]
                    if agent in reviewers else [])
        if problems and (posts or len(commands) != 1):
            note = f" {STATED_FORM_NOTE}" if len(commands) == 1 else ""
            decision = _stricter(decision, Decision("deny", _VERDICT_TABLE_REASON.format(
                "; ".join(problems)) + note))

    # _requoted quotes every brace, so a requoted command cannot expand past the limits: it
    # is not lexed for this, and a chain of runners is lexed once (#372, #375).
    if any(not c.requoted and _braces_overflow(c.raw) for c in commands):
        decision = _stricter(decision, Decision("deny", (
            "The policy cannot expand the braces of this command (too many words, or nested "
            "too deep), so it cannot see what runs; write the words out (template ADR 0014).")))
    # A docker short-option group the policy cannot read may hide the subcommand: every
    # caller is denied, before the rules so the reason names the group (#1686).
    unknown = _docker_unknown_option(commands)
    if unknown is not None:
        decision = _stricter(decision, Decision("deny", _DOCKER_UNKNOWN_OPTION_REASON.format(
            *unknown)))
    # So does a global option before a compose lifecycle verb whose value the shell builds
    # at run time, read on the marked parse, where a substitution keeps a `$` (#1819). With
    # either, the policy did not read the project name, so exempt() is not asked about the
    # compose-lifecycle rule on this line. The line is parsed again only when it holds such
    # a command, read with a substitution as empty, so no other line pays for it.
    unread_option = (_compose_unread_option(_line_commands(command, mark=True))
                     if ("$" in command or "`" in command) and any(
                         _compose_lifecycle(c.words) is not None for c in commands)
                     else None)
    # A process substitution as a value, or a value the shell expands without a `$` or a
    # backtick (a `~`, a glob, a brace), is not read either (review of PR #1821); each is
    # looked for only on a line that holds its characters.
    if unread_option is None and ("(" in command and ("<" in command or ">" in command)):
        unread_option = _compose_substituted_option(command, commands)
    if unread_option is None and any(mark in command for mark in "~*?[{"):
        unread_option = _compose_expanded_option(commands)
    if unread_option is not None:
        decision = _stricter(decision, Decision("deny", _COMPOSE_UNREAD_OPTION_REASON.format(
            unread_option)))
    # A subcommand word the shell expands without a `$` (a `~`, a glob) may be a lifecycle
    # verb the policy did not read: every caller is denied, and exempt() is not asked (#1822).
    unread_verb = (_compose_expanded_verb(commands)
                   if any(mark in command for mark in "~*?[") else None)
    if unread_verb is not None:
        decision = _stricter(decision, Decision("deny", _COMPOSE_EXPANDED_VERB_REASON.format(
            unread_verb)))
    compose_unread = (unknown is not None or unread_option is not None
                      or unread_verb is not None)

    # Each segment is written out once for all the rules, and not kept: a chain's segments
    # share their words, not their text (#375). The matches are then judged rule by rule,
    # each rule's in the order of the commands, as before.
    rules = (tuple(SHARED_RULES) + _bot_branch_rules(config) + tuple(extra_rules)
             + _project_rules(project))
    matched = [[] for _ in rules]
    # A git command that a runner adds words to at run time is judged with each word that
    # trips a gate written in (#597).
    judged = commands + _run_time_variants(commands, config)
    # A git option the policy does not know may take the next word as its value: that
    # reading is judged beside the one where it takes none (#990).
    judged += _git_value_readings(judged)
    for c in judged:
        seg = c.segment
        for found, rule in zip(matched, rules):
            if ((re.search(rule.pattern, seg) or _make_target_matches(rule, c)
                 or _compose_lifecycle_matches(rule, c)) and _assigns(rule, c)):
                found.append(c)
    if ("$(" in command or "`" in command) and any(
            rule.assignments is not None or rule.globals is not None for rule in rules):
        # A substitution reads as empty in an assignment (`env $(printf G)OFLAGS=x`) or a
        # global option (`docker -H $(cat h) ps`); the marked parse keeps a `$` in its place,
        # so a rule on names or values the shell builds sees it (template ADR 0048, #1626).
        for c in _line_commands(command, mark=True):
            seg = c.segment
            for found, rule in zip(matched, rules):
                if ((rule.assignments is not None or rule.globals is not None)
                        and re.search(rule.pattern, seg) and _assigns(rule, c)):
                    found.append(c)
    for found, rule in zip(matched, rules):
        for c in found:
            if (rule.id in EXEMPTABLE and exempt is not None
                    and not (rule is _COMPOSE_RULE and compose_unread)
                    and _exempts(exempt, declared, rule.id, c, config)):
                continue
            if rule in _TAG_LIST_RULES and _git_tag_list(c.words):
                continue
            if rule is _LOCAL_MERGE_RULE and _upstream_fast_forward(c):
                continue
            if rule in _RECORD_RULES and _record_mention(rule, c, command, commands):
                continue
            decision = _stricter(decision, Decision(rule.action, rule.reason))
        if rule in _RECORD_RULES and _record_substitution_write(rule, command, commands):
            decision = _stricter(decision, Decision(rule.action, rule.reason))
    # A line the cheap checks clear is not read again for each of its commands (#1475).
    merges = _may_hide_merge(command)
    janitor = not _gate_unnamed(command, _JANITOR_GATE)
    # For a subagent, the text of an inert python program that names the janitor script is
    # data on a line that can run none of it (#1861); the main session is asked as before.
    janitor_data = (_janitor_data_programs(command, _launch_coprocs(commands))
                    if janitor and agent is not None and _janitor_named(command)
                    else frozenset())
    for c in judged:  # after the rules, so a rule's reason comes first (#410)
        decision = _stricter(decision, _push_decision(c.words, config))
        if merges and _hidden_merge(c):
            decision = _stricter(decision, Decision("deny", _LOCAL_MERGE_RULE.reason))
        if janitor and _janitor_remote_delete(
                c, bool(janitor_data) and not c.requoted and c.raw in janitor_data):
            decision = _stricter(decision, Decision("ask" if agent is None else "deny",
                                                    JANITOR_DELETE_REASON))
    # Text that names the remote delete, on a subagent's line that may run it (#1890).
    if janitor and agent is not None and _janitor_text_delete(command, commands):
        decision = _stricter(decision, Decision("deny", JANITOR_DELETE_REASON))
    # An option before git's subcommand that the policy does not know makes the command
    # unreadable: the main session is asked here, and a subagent denied below (#990).
    unknown = _git_unknown_option(commands)
    if agent is None and unknown is not None:
        decision = _stricter(decision, Decision("ask", _GIT_UNKNOWN_OPTION_REASON.format(
            unknown.partition("=")[0])))
    # After the rules, so a record's own reason (the verdict or merge decision log) comes first:
    # any subagent write into the git directory is denied, as it may start a role (#942), with
    # the kind of write seen (#1286).
    marked = (_line_commands(command, mark=True) if agent is not None or any(
        c.words and (c.words[0] == "git" or c.words[0] in _GATED_SUBCOMMANDS) for c in commands)
        else ())
    coder = {}
    git_dir_write = (_launch_git_dir_writes(command, marked, coder) if agent is not None
                     else None)
    if git_dir_write:
        reason = _git_dir_write_reason(git_dir_write, command, coder.get("program"),
                                       coder.get("unread"))
        # A code deny that names a stated form is left out of the second judgement, as the
        # unread python write is, unless that write is on the line too: then the line has
        # two objections and the note drops (#1629).
        if posts or launch_start == "python" or not names_form(reason):
            decision = _stricter(decision, Decision("deny", reason))
    if agent is not None and decision.action != "deny":
        protected_target = _agent_destination_shell_write(command, commands, cwd=cwd)
        if protected_target:
            decision = _stricter(decision, Decision(
                "deny", _AGENT_PROTECTED_WRITE_REASON.format(protected_target)))
    # The main session is asked before a shell write to the Grok configuration, which a
    # later Grok session enforces from and which has no config-change event (#1386). The
    # ask follows the write destinations the subagent check resolves (quotes, the line's own
    # variables, globs, `.` segments, `~`, `$GROK_HOME`), not the raw text, and the filter
    # lets it see a Grok target after another protected one. A destination the policy cannot
    # resolve (an unset variable, a glob that matches no name here) is not asked. A line no
    # spelling of which can reach a Grok file is not lexed again (_grok_write_possible).
    if agent is None and decision.action == "allow" and _grok_write_possible(command, cwd):
        protected_target = _agent_destination_shell_write(command, commands, cwd=cwd,
                                                          accept=_grok_target)
        if protected_target:
            decision = _stricter(decision, Decision(
                "ask", _MAIN_GROK_WRITE_REASON.format(protected_target)))
    # Without a cwd (a synthetic call) the checkout is unknown, and the decision stays (#1134).
    if agent is not None and cwd is not None and decision.action != "deny":
        mutation = _agent_main_checkout_mutation(command, commands, cwd)
        if mutation:
            decision = _stricter(decision, Decision(
                "deny", _MAIN_CHECKOUT_MUTATION_REASON.format(agent, *mutation)))
    # The main session is asked before it takes its checkout off the sprint branch (#1136).
    if agent is None and cwd is not None and decision.action == "allow":
        switch = _lead_sprint_branch_switch(command, commands, cwd)
        if switch:
            decision = _stricter(decision, Decision(
                "ask", _LEAD_SPRINT_SWITCH_REASON.format(*switch)))

    # Project patterns keep their v1 semantics: unanchored search over the raw command.
    for rule in project_rules(config):
        if re.search(rule.pattern, command):
            decision = _stricter(decision, Decision(rule.action, rule.reason))

    if refused:
        decision = _stricter(decision, Decision("deny", (
            f"The {agent} agent may not run the review_commands entry `{refused}`: it names "
            f"{_writing_script(refused)}, a template script that writes, pushes, or merges, "
            f"which no review_commands entry allows (template ADR 0023).")))
    elif wait_bounds:
        decision = _stricter(decision, Decision("deny", (
            f"The {agent} agent may run python3 {_CHECK_WAIT_SCRIPT} only with --timeout from 1 "
            f"to {_CHECK_WAIT_MAX_TIMEOUT} seconds and --interval of at least "
            f"{_CHECK_WAIT_MIN_INTERVAL} seconds, the bounds the script enforces; run it with "
            f"values inside them, or without the options for the defaults (#328).")))
    elif integration:
        decision = _stricter(decision, Decision("deny", (
            f"The {agent} agent does not run the integration gate by default: "
            f"{_INTEGRATION_GATE_KEY} is not one of its gate keys ({', '.join(_GATE_KEYS)}). "
            f"Cite the gate from CI, or leave it to the maintainer; a project whose "
            f"{agent} runs it lists the same line in review_commands in .agents/config.json "
            f"(#1770, template ADR 0016).")))
    elif outside:
        hint = _REVIEW_COMMANDS_HINT if outside.endswith(" is not an allowed command") else ""
        decision = _stricter(decision, Decision("deny", (
            f"The {agent} agent may only run plain commands from the read-only allowlist, "
            f"joined by &&, ||, ;, or |, each with a literal command word and literal "
            f"arguments ({outside}){hint}; do not re-run this line or a part of it in another "
            f"form: read with Read, Grep, or Glob instead, or report the deny "
            f"(template ADR 0016).{plain or ''}")))
    # Last, so a rule that already judges the line keeps its reason: a subagent's git
    # subcommand must be a literal word (#942).
    if agent is not None and (unknown is not None or _git_expanded_subcommand(marked)):
        decision = _stricter(decision, Decision("deny", _AGENT_GIT_SUBCOMMAND_REASON))
    elif agent is None:
        # The main session cannot read such a subcommand either: it is asked (#1025).
        unread_git = _git_unread_subcommand(marked)
        if unread_git is not None:
            decision = _stricter(decision, Decision(
                "ask", _GIT_EXPANDED_SUBCOMMAND_REASON.format(unread_git)))
    # The subcommand of another gated program: the main session is asked and a subagent
    # denied (#1027).
    gated = _expanded_gated_subcommand(marked)
    if gated is not None:
        decision = _stricter(decision, Decision(
            "ask" if agent is None else "deny", _EXPANDED_SUBCOMMAND_REASON.format(*gated)))
    # After every parse of the line: a construct the policy may read otherwise than bash
    # leaves a line with a gated program unreadable (the shared guard, #1058).
    unmodelled = _unmodelled(command)
    if unmodelled is not None and _names_gated(command, commands, rules, agent):
        decision = _stricter(decision, Decision("ask" if agent is None else "deny",
                                                UNMODELLED_REASON.format(unmodelled)))
    # Last, after every parse of the line: one that ended with a quote or a construct open
    # leaves the line unreadable (see _Reading).
    reading = getattr(_lexed, "reading", None)
    if reading is not None and reading.open_end:
        decision = _stricter(decision, Decision("ask" if agent is None else "deny",
                                                OPEN_LINE_REASON))
    return decision


def _may_stage(command):
    """False when the _Command cannot be a `git add` for _stages_directory: its segment is
    shlex.join of its normalized words, which shlex.split reads back, so only one whose first
    two words are `git add` can be. Its segment is not written out and split for this, so the
    commands of a chain are not (#375)."""
    segment = command._segment
    return not isinstance(segment, _Text) or segment.words[:2] == ["git", "add"]


def _stages_directory(segment, is_directory):
    """True when a `git add` segment names a directory other than the generated mirror."""
    try:
        tokens = shlex.split(segment)
    except ValueError:
        tokens = segment.split()
    if tokens[:2] != ["git", "add"]:
        return False
    after_separator = False
    for token in tokens[2:]:
        if token == "--" and not after_separator:
            after_separator = True
            continue
        if token.startswith("-") and not after_separator:
            continue
        if os.path.normpath(token) == GENERATED_MIRROR:
            continue
        if is_directory(token):
            return True
    return False


def _resolved(is_directory, workdir):
    """`is_directory` for paths relative to `git -C <workdir>`."""
    if not workdir:
        return is_directory
    return lambda path: is_directory(os.path.join(workdir, path))


def command_segments(command):
    """Split a shell command line into normalized simple-command strings."""
    return [c.segment for c in _commands(command)]


def _commands(command, mark=False, parts=False):
    """Split a shell command line into _Commands, recursing into substitutions and shell input.

    With `mark`, each substitution leaves _SUBSTITUTED in its word, and a simple command fed an
    unquoted heredoc whose body the shell expands ends with the word _EXPANDED_HEREDOC: the
    hidden-post check needs both, the rules see neither. With `parts`, the result is the parts
    of the _Commands (see _expanded).

    The commands of a substitution are read by recursion, one call per level as deep as
    substitutions nest: each level is written inside the one around it, and an error past
    Python's limit fails closed (evaluate_in_time).
    """
    heredocs, readers = {}, {}
    raw_segments, substitutions = _split(command, mark, heredocs, readers)
    reading = getattr(_lexed, "reading", None)
    if reading is not None and reading.tracked and any(
            raw not in reading.lenient and _ends_open(raw, reading) for raw in raw_segments):
        reading.open_end = True
    found = [functools.partial(_normalize_parts, raw, mark, tuple(heredocs.get(index, ())))
             for index, raw in enumerate(raw_segments)]
    for k, sub in enumerate(substitutions):
        commands = _commands(sub, mark)
        if k in readers:
            # A heredoc fed to a shell runs with the shell's assignments (template ADR 0048).
            _inherit([commands], _leading_assignments(raw_segments[readers[k]]))
        found.append(commands)
    return found if parts else _expanded(found)


def _ends_open(raw, reading):
    """True when the word lexer ends the simple command `raw` with a quote or a construct
    still open (see _Reading). It is lexed as the checks that read its words lex it, once
    (see _lex_words), whether or not its braces overflow, which those checks judge."""
    _braces_overflow(raw)
    return raw in reading.opened


class _Inherited:
    """A pending part (see _expanded) whose _Commands also carry `assigned`: the leading
    assignments of the command that runs them from a string (`sh -c`, `eval`, a heredoc or
    here-string fed to a shell) or as a runner, which their process inherits (template ADR
    0048). A part inherited again merges the assignments, so nesting adds no call depth."""

    __slots__ = ("part", "assigned")

    def __init__(self, part, assigned):
        self.part, self.assigned = part, assigned

    def __call__(self):
        return _inherit(self.part(), self.assigned)


def _inherit(parts, assigned):
    """`parts` (see _expanded) with `assigned` before the assignments of each _Command they
    stand for (see _Inherited); the _Commands already made take them in place.

    It mutates its argument (#498): each _Command in a list of `parts` gets its `assignments`
    replaced, and the same list object is returned, not a copy. Callers pass lists made for
    this call only; a list shared with another caller would carry these assignments there.
    _commands relies on the mutation for a heredoc fed to a shell: it drops the result."""
    if not assigned:
        return parts
    assigned = tuple(assigned)
    found = []
    for part in parts:
        if isinstance(part, list):
            for c in part:
                if isinstance(c, _Command):
                    c.assignments = assigned + c.assignments
            found.append(part)
        elif isinstance(part, _Inherited):
            found.append(_Inherited(part.part, assigned + part.assigned))
        else:
            found.append(_Inherited(part, assigned))
    return found


class _Fed:
    """A pending part (see _expanded) whose _Commands are run by a runner that adds words to
    them at run time (#597): `slots` are its run-time slots (see _run_time_slots), which each
    _Command takes beside those of its own prefix words, through any chain of runners. A part
    fed again merges the slots, so nesting adds no call depth."""

    __slots__ = ("part", "slots")

    def __init__(self, part, slots):
        self.part, self.slots = part, slots

    def __call__(self):
        return _feed(self.part(), self.slots)


def _feed(parts, slots):
    """`parts` (see _expanded) with `slots` merged into the run-time slots of each _Command
    they stand for (see _Fed); like _inherit, it changes the _Commands already made in place."""
    if slots == _NOT_FED:
        return parts
    found = []
    for part in parts:
        if isinstance(part, list):
            for c in part:
                if isinstance(c, _Command):
                    c.fed = _merged_slots(c.fed, slots)
            found.append(part)
        elif isinstance(part, _Fed):
            found.append(_Fed(part.part, _merged_slots(part.slots, slots)))
        else:
            found.append(_Fed(part, slots))
    return found


def _merged_slots(first, second):
    """The run-time slots of a command that both `first` and `second` add words to."""
    return first[0] or second[0], first[1] | second[1]


def _leading_assignments(raw):
    """The leading assignments of the simple command `raw` (see _unwrap_words)."""
    assigned = []
    _unwrap_words(_Words.of(_shell_words(raw)), assigned)
    return assigned


def _stricter(a, b):
    return b if _PRECEDENCE[b.action] > _PRECEDENCE[a.action] else a


def _split(cmd, mark=False, heredocs=None, readers=None):
    """Split on control operators outside quotes; extract the text the shell will also run.

    That text is each $(...) and `...` body, a heredoc fed to a shell (`bash <<EOF`), and the
    substitutions inside an unquoted heredoc body (`cat <<EOF` runs `$(...)` in its body).
    `mark` is described in _commands. `heredocs`, when given, maps a segment's index to the
    heredoc bodies its command reads, as the shell feeds them (None when a body does not end
    on an exact delimiter line, so the policy cannot be sure where bash ends it). `readers`,
    when given, maps the index of each substitution that is a heredoc fed to a shell to the
    index of the segment whose command reads it.
    """
    segments, substitutions, buf = [], [], []
    quote = None
    pending_heredocs = []
    # The brackets open in an array subscript, whether no later `[` can open one, and what
    # tells (see _Subscripts).
    depth, settled, subscripts = 0, False, None
    placeholder = _SUBSTITUTED if mark else '""'
    # The constructs open around cmd[i] that bash reads to their matching bracket (see
    # _track_construct): inside one, a `#` starts no comment and a `<<` opens no heredoc.
    # How the evaluation reads them, and whether this text is the body of a substitution
    # whose end the policy could not find (see _Reading).
    constructs = None
    reading = getattr(_lexed, "reading", None)
    tracked = reading is None or reading.tracked
    lenient = reading is not None and cmd in reading.lenient
    unclosed = False  # a `$(`, a backtick, or a `$'` with no end
    i, n = 0, len(cmd)

    def flush():
        nonlocal settled, subscripts
        settled, subscripts = False, None
        while buf and buf[-1] == "\\\n":  # bash drops a backslash-newline before a comment
            buf.pop()
        text = "".join(buf).strip()
        if text:
            segments.append(text)
        buf.clear()

    while i < n:
        c = cmd[i]
        if quote == "'":
            buf.append(c)
            if c == "'":
                quote = None
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            buf.append(cmd[i:i + 2])
            i += 2
            continue
        # The construct around cmd[i] before it is read, whose closing bracket it may be.
        around = constructs[-1] if constructs else None
        if tracked and (constructs is not None or c in _CONSTRUCT_STARTS):
            constructs = _track_construct(constructs, cmd, i, quote)
            if constructs is not None and reading is not None:
                reading.changed = True  # a construct is open (see _Reading)
        if c == "$" and cmd[i + 1:i + 2] == "(":
            end = _closing_paren(cmd, i + 2)
            body = cmd[i + 2:end]
            if (tracked and reading is not None and not body.startswith("(")
                    and ("<<" in body or "#" in body)):
                # _closing_paren reads no heredoc or comment: where bash ends the body
                # elsewhere, the body is read as bash reads it in the daily commit message
                # form and in the `bash` reading, and the line is unmodelled otherwise; its
                # `bash` reading is judged too (#1058).
                actual, daily = _substitution_end(cmd, i + 2, quote)
                if actual != end and not (daily or reading.bash):
                    reading.differs = True
                    reading.flag("a heredoc or comment in `$(...)`", True)
                elif actual != end:
                    end, body = actual, cmd[i + 2:actual]
                    reading.changed = True
            if tracked and body.startswith("(") and end < n:
                # `$((...))` is arithmetic: its body is read as the command `((...))`, so a
                # `#` or `<<` in it stays inside the construct, with the same segments as
                # before (#974). An unclosed `$((` keeps its text: it is open at the end.
                body = "(" + body + ")"
                if reading is not None:
                    reading.changed = True
            elif end == n and reading is not None and _hidden_close(body):
                # _closing_paren does not read heredocs or comments, so a quote in one
                # hides the `)` (a commit message heredoc saying "don't"): the body runs
                # to the end, and its end state says nothing.
                reading.lenient.add(body)
                reading.changed = True
                lenient = True
            unclosed |= end == n
            substitutions.append(body)
            buf.append(placeholder)
            i = end + 1
            continue
        if c == "`":
            end = _closing_backtick(cmd, i + 1)
            unclosed |= end == n
            substitutions.append(cmd[i + 1:end])
            buf.append(placeholder)
            i = end + 1
            continue
        if quote == '"':
            if c in "'\"" and around is not None and around[2] == '"' and reading is not None:
                # A quote inside a double-quoted `${...}` or `$[...]` is a quote to bash's
                # parser and text or an end to _split (#1027, #1058).
                reading.flag(_construct_text(cmd, around, i), True)
            buf.append(c)
            if c == '"':
                quote = None
            i += 1
            continue
        if c == "$" and cmd[i + 1:i + 2] in _SPECIAL_PARAMETERS:
            buf.append(cmd[i:i + 2])  # `$$'` is the PID, then a plain quote
            i += 2
            continue
        if c == "$" and cmd[i + 1:i + 2] == "'":
            end, closed = _ansi_c_end(cmd, i)  # a backslash escapes the next character, `'` too
            unclosed |= not closed
            buf.append(cmd[i:end])
            i = end
            continue
        if c == "[" and not depth and not settled and buf and _NAME_CHAR.match(buf[-1]):
            if subscripts is None:
                subscripts = _Subscripts()
            opens, settled = subscripts.state(buf)
            depth = int(opens)
            buf.append(c)
            i += 1
            continue
        if depth and c not in "'\"":
            # Inside a subscript, blanks and control operators stay in the word (`A[x;y]=1`).
            depth += (c == "[") - (c == "]")
            buf.append(c)
            i += 1
            continue
        if c == "#" and _starts_word(buf) and constructs is None:
            end = cmd.find("\n", i)  # a comment: bash reads the next line as a new command
            i = n if end == -1 else end
            continue
        if c in "'\"":
            quote = c
            buf.append(c)
            i += 1
            continue
        if c == "<" and cmd.startswith("<<<", i):
            # A here-string is one operator and its word, never a heredoc: no body follows,
            # so the next line is a command (#969).
            buf.extend("<<<")  # three characters, so buf[-1] stays "<" as before
            i += 3
            continue
        if c == "<" and cmd.startswith("<<", i):
            match = _HEREDOC.match(cmd, i)
            if match and constructs is None:  # inside a construct a `<<` opens no heredoc
                # The heredoc's simple command becomes segments[len(segments)] on flush.
                pending_heredocs.append((match.group(3), bool(match.group(2)), len(segments),
                                         bool(match.group(1))))
                buf.append(match.group(0))
                i = match.end()
                continue
        if c == "\n" and pending_heredocs and constructs is None:
            # Inside a construct the newline stays in its word: the bodies follow the line
            # on which it closes.
            flush()
            # Whether a command is a shell is read from all of it, once: a heredoc written
            # before the command word feeds it too (`<<A sh`, `env <<A bash <<B`, #162).
            shells = {index: index < len(segments) and _feeds_shell(segments[index])
                      for _, _, index, _ in pending_heredocs}
            bodies, i = _heredoc_bodies(cmd, i + 1,
                                        [(d, dash) for d, _, _, dash in pending_heredocs])
            for (body, fed), (_, quoted, index, _) in zip(bodies, pending_heredocs):
                to_shell = shells[index]
                if heredocs is not None:
                    heredocs.setdefault(index, []).append(
                        fed if fed is None or quoted else _unquoted_heredoc(fed))
                if to_shell:
                    if readers is not None:
                        readers[len(substitutions)] = index
                    substitutions.append(body)
                elif not quoted:
                    substitutions.extend(_body_substitutions(body))
                    if mark and ("$" in body or "`" in body) and index < len(segments):
                        segments[index] += " " + _EXPANDED_HEREDOC
            pending_heredocs = []
            continue
        if _in_redirection(cmd, i, buf):
            # `>&`, `<&`, `>|`, `&>`, `&>>` are one redirection operator, not a control
            # operator (bash manual, REDIRECTION): `2>&1 git push` runs the push (#162).
            buf.append(c)
            i += 1
            continue
        if c in ";&|()\n" or (c in "{}" and _reserved_brace(cmd, i, buf)):
            if around is not None and around[4] != "(" and reading is not None:
                # bash keeps an operator inside `${...}`, `$[...]`, or an extglob group in
                # its word (#1027): the `bash` reading keeps it there too, and the others
                # record it (#1058).
                if reading.bash:
                    buf.append(c)
                    i += 1
                    continue
                reading.differs = True
                reading.flag(_construct_text(cmd, around, i), False)
            flush()
            i += 1
            continue
        buf.append(c)
        i += 1
    flush()
    if reading is not None and tracked:
        if lenient:
            reading.lenient.update(segments)
        elif quote is not None or constructs is not None or unclosed:
            reading.open_end = True
    return segments, substitutions


# The characters that may open a construct _track_construct follows.
_CONSTRUCT_STARTS = frozenset("$(@?*+!")
# The last characters of a command so far on which _lex_scan pauses: what they mean depends
# on the next character (a backslash, or the start of a construct).
_LEX_PAUSES = _CONSTRUCT_STARTS | {"\\"}
# The pauses of a scan that does not follow the constructs, as before #974.
_BASE_PAUSES = frozenset("\\$")


def _track_construct(constructs, cmd, i, quote):
    """The constructs open after cmd[i], given those open before it (None when none), where
    `quote` is _split's quote state at cmd[i] (never `'`) (#974).

    bash reads a parameter expansion `${...}`, an arithmetic expansion `$[...]`, an
    arithmetic command `((...))` (and `$((...))`, which _split reads as one), and an extglob
    group (`@(`, `?(`, `*(`, `+(`, `!(`) to its matching bracket: a `#` in it starts no comment
    and a `<<` opens no heredoc, so a substitution after either still runs. Each open
    construct is a frame `[open, close, quote, depth]`: the brackets of its kind, written in
    the quote state it opened in, are counted as bash's parser counts them (parse.y,
    parse_matched_pair), and it closes when they balance. Only `${` and `$[` open in double
    quotes; the others are unquoted.

    - `${...}` counts only a nested `${`, which opens a frame of its own: bash closes
      `${x:-{}`, `${x#{}`, and `${x//{/a}` at their first `}` (bash manual, Parameter
      Expansion), so a lone `{` is not counted (#1026).
    - `$[...]`, `((...))`, and an extglob group count every bracket of their kind (bash
      manual, Arithmetic Expansion, Compound Commands, Pattern Matching).
    - Inside `${...}` or `$[...]` a `((` or an extglob opener is text: bash reads no group
      there, so `${x/@(}/w}` closes at its `}` too.

    Where the policy still reads a construct open past bash's end (a single quote inside a
    double-quoted `${...}` is a quote to bash's parser, not to _split), the text after it is
    judged both ways (see _Reading).

    A frame also keeps its kind (`{`, `[`, `(` for `((`, or the extglob character) and the
    index of its opener, which the shared guard reads (#1058).
    """
    c, following = cmd[i], cmd[i + 1:i + 2]
    if c == "$" and following in ("{", "["):
        constructs = constructs or []
        # A `${` frame counts its own `{` here, since no later `{` is counted.
        constructs.append([following, "}" if following == "{" else "]", quote,
                           int(following == "{"), following, i])
        return constructs
    if quote is None and following == "(" and c in "(@?*+!" and (
            not constructs or constructs[-1][0] == "("):
        constructs = constructs or []
        constructs.append(["(", ")", None, 0, c, i])
    if constructs:
        frame = constructs[-1]
        if quote == frame[2]:
            if c == frame[1]:
                frame[3] -= 1
                if frame[3] <= 0:
                    constructs.pop()
            elif c == frame[0] and c != "{":
                frame[3] += 1
    return constructs or None


def _in_redirection(cmd, i, buf):
    """True when the unquoted `&` or `|` at cmd[i] belongs to a redirection operator: the `&`
    of `>&` and `<&`, the `|` of `>|`, or the `&` that opens `&>` and `&>>`. `buf` holds the
    simple command typed so far; an unquoted `<` or `>` in it is always an operator. `|&`,
    `&&`, `||`, and a lone `&` or `|` stay control operators."""
    c = cmd[i]
    if c == "&":
        return (bool(buf) and buf[-1] in ("<", ">")) or cmd[i + 1:i + 2] == ">"
    return c == "|" and bool(buf) and buf[-1] == ">"


# Words after which bash still reads a reserved word: `if {`, `then {`, `time -p {`, `done }`.
_BEFORE_RESERVED = _KEYWORDS | {"time", "-p"}
# The fragments of a simple command _reserved_brace reads to find its first words.
_RESERVED_SCAN = 256
# The last _RESERVED_SCAN fragments _reserved_brace read from a longer command, and the words
# it found in them: past the scan the fragments it reads stay the same until the command ends.
_reserved_seen = ([], [])
# The steps of brace matching and expansion the policy has taken, for the tests (#321): each
# function adds the characters it reads or writes, once per call, so counting costs nothing
# per character and changes no decision. The tests reset it and bound it linearly.
_brace_steps = 0
# The characters the lexer has read (_lex_scan), counted and bounded the same way (#356).
_lex_steps = 0
# The words _unwrap_parts and _segment_environment_change read or copy walking the leading
# words of a simple command, counted and bounded the same way (#360).
_unwrap_steps = 0


def _reserved_brace(cmd, i, buf):
    """True when the unquoted `{` or `}` at cmd[i] is bash's reserved word, which opens or
    closes a group: a whole word in command position (#156). Anywhere else bash keeps it in
    its word (`x{}`, `{owner}`, `echo {`), and so does the policy.

    `buf` holds the simple command typed so far. A function body (`function f {`,
    `coproc name {`) is in command position too.
    """
    if cmd[i + 1:i + 2] not in ("", " ", "\t", "\n", ";", "&", "|", "(", ")", "<", ">"):
        return False
    if buf and buf[-1] not in (" ", "\t"):
        return False
    # Only the first words decide, so only the start of a long command is read: a line of
    # many braces stays linear. Past the start, a brace that may be reserved splits.
    # A fragment can be long (a whole `$'...'` string), so once the command is past the scan
    # its words are read once and kept, not joined again for every later brace (#321); the
    # cached scan is compared by value, fragment by fragment, with the start of buf, which a
    # growing buf keeps equal, and the words depend on the fragments alone, so reusing them
    # changes no decision.
    global _brace_steps, _reserved_seen
    truncated = len(buf) > _RESERVED_SCAN
    scanned = buf[:_RESERVED_SCAN]
    _brace_steps += len(scanned) + 1
    if truncated and scanned == _reserved_seen[0]:
        words = _reserved_seen[1]
    else:
        text = "".join(scanned)
        _brace_steps += len(text)
        words = text.split()
        if truncated:
            words = words[:-1]
    if truncated:
        _reserved_seen = (scanned, words)
    skip = 0
    while skip < len(words) and words[skip] in _BEFORE_RESERVED:
        skip += 1
    words = words[skip:]
    if truncated:
        return len(words) < 3 and (not words or words[0] in ("function", "coproc"))
    return (not words or (words[0] == "function" and len(words) == 2)
            or (words[0] == "coproc" and len(words) <= 2))


def _starts_word(buf):
    """True when the next character of a simple command (`buf`, typed so far) begins a word:
    `buf` is empty or ends in a blank or a redirection operator. A backslash-newline is gone
    before bash reads words, so it is skipped."""
    k = len(buf) - 1
    while k >= 0 and buf[k] == "\\\n":
        k -= 1
    return k < 0 or buf[k] in (" ", "\t", "<", ">")


def _closing_paren(cmd, start):
    """The index of the `)` that ends the `$(...)` body starting at cmd[start] (len(cmd) when
    none). A backslash outside single quotes escapes the character after it (#162)."""
    depth = 1
    quote = None
    j = start
    while j < len(cmd):
        c = cmd[j]
        if quote == "'":
            if c == quote:
                quote = None
        elif c == "\\":
            j += 2
            continue
        elif quote:
            if c == quote:
                quote = None
        elif c == "$" and cmd[j + 1:j + 2] in _SPECIAL_PARAMETERS:
            j += 2
            continue
        elif c == "$" and cmd[j + 1:j + 2] == "'":
            j = _ansi_c_end(cmd, j)[0]
            continue
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return len(cmd)


def _hidden_close(body):
    """True when a `)` follows a `<<` or a `#` in `body`, the text after an unclosed `$(`: a
    heredoc or comment there may hold a quote that hid that `)` from _closing_paren, as in
    a commit message heredoc saying "don't" (#1026). A body with no `)` after either ends
    open whatever its heredocs and comments hold."""
    marks = [k for k in (body.find("<<"), body.find("#")) if k != -1]
    return bool(marks) and body.find(")", min(marks)) != -1


def _construct_text(cmd, frame, i):
    """The text of the construct `frame` (see _track_construct) from its opener to cmd[i],
    as the shared guard's reason names it: shortened, with a newline written `\\n`."""
    text = cmd[frame[5]:i + 1]
    if len(text) > 32:
        text = text[:14] + "..." + text[-14:]
    return "`%s`" % text.replace("\n", "\\n")


def _substitution_end(cmd, start, quote):
    """(end, daily): where bash ends the `$(...)` body at cmd[start] (len(cmd) when it does
    not), and whether the policy reads it there in every reading, given `quote`, the quote
    around the `$(` (#1058).

    bash reads the body's heredocs and comments, which _closing_paren does not, so a quote or
    a `)` in one moves the end it finds. This scan reads them as _split reads a line: a `#`
    that starts a word begins a comment to the end of its line, and the lines after one that
    opens heredocs (_HEREDOC) are their bodies (_heredoc_bodies). Where it ends the body
    otherwise than _closing_paren, its end is read in every reading only for the commit
    message form agents write every day (`git commit -m "$(cat <<'EOF' ... EOF\n)"`): the
    `$(` stands in double quotes, its `)` is followed by the closing `"`, and no command text
    follows the first heredoc body or comment in it, so nothing bash runs is in the text the
    two ends read differently. Any other line is unmodelled (see _Reading)."""
    depth, inner, j, n = 1, None, start, len(cmd)
    pending, hidden, code = [], n, start
    while j < n:
        c = cmd[j]
        if inner == "'":
            if c == "'":
                inner = None
            code = j + 1
        elif c == "\\":
            j += 2
            code = min(j, n)
            continue
        elif inner:
            if c == inner:
                inner = None
            code = j + 1
        elif c == "$" and cmd[j + 1:j + 2] in _SPECIAL_PARAMETERS:
            j += 2
            code = j
            continue
        elif c == "$" and cmd[j + 1:j + 2] == "'":
            j = code = _ansi_c_end(cmd, j)[0]
            continue
        elif c in "'\"":
            inner, code = c, j + 1
        elif c == "#" and (j == start or cmd[j - 1] in " \t\n;&|()<>"):
            hidden = min(hidden, j)
            newline = cmd.find("\n", j)
            j = n if newline == -1 else newline
            continue
        elif c == "<" and cmd.startswith("<<<", j):
            j = code = j + 3
            continue
        elif c == "<" and cmd.startswith("<<", j) and _HEREDOC.match(cmd, j):
            match = _HEREDOC.match(cmd, j)
            pending.append((match.group(3), bool(match.group(1))))
            j = code = match.end()
            continue
        elif c == "\n" and pending:
            hidden = min(hidden, j + 1)
            j = _heredoc_bodies(cmd, j + 1, pending)[1]
            pending = []
            continue
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                break
        if not c.isspace():
            code = j + 1
        j += 1
    if j >= n:
        return n, False
    return j, quote == '"' and cmd[j + 1:j + 2] == '"' and code <= hidden


def _closing_backtick(text, start):
    """The index of the backtick that ends the `...` body starting at text[start] (len(text)
    when none). A backslash escapes the character after it, a backtick too (#162)."""
    j = start
    while j < len(text):
        if text[j] == "\\":
            j += 2
        elif text[j] == "`":
            return j
        else:
            j += 1
    return len(text)


# The special parameters that are one character after `$` (bash manual, Special Parameters).
# bash reads `$` and that character as one unit, so `$$'...'` is the PID and then a plain
# single-quoted string, never ANSI-C quoting. An empty string is not in the set.
_SPECIAL_PARAMETERS = frozenset("$?!#-@*0123456789")


def _ansi_c_end(text, start):
    """(end, closed) for the `$'...'` word part that starts at text[start] (bash manual,
    QUOTING, ANSI-C Quoting): `end` is the index after it, len(text) when it is not closed.
    Inside it a backslash escapes the next character, so `\\'` does not end it."""
    j, n = start + 2, len(text)
    while j < n:
        if text[j] == "\\":
            j += 2
        elif text[j] == "'":
            return j + 1, True
        else:
            j += 1
    return n, False


# The one-character escapes of `$'...'` (bash manual, ANSI-C Quoting).
_ANSI_C_ESCAPES = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n",
                   "r": "\r", "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?"}
_HEX_DIGITS = "0123456789abcdefABCDEF"


def _ansi_c(body):
    """(text, exact): the text bash makes of the inside of a `$'...'` (`body`), as bash 5
    decodes it: `\\n` and the other one-character escapes, `\\nnn` (octal), `\\xHH`, `\\x{H...}`,
    `\\uHHHH`, `\\UHHHHHHHH`, and `\\cX`; an unknown escape keeps its backslash, and a NUL ends
    the text. `exact` is False when the text holds a character that depends on the locale or
    is a raw byte (past ASCII), so a post that holds it counts as hidden."""
    out, exact, i, n = [], True, 0, len(body)

    def digits(k, allowed, most):
        end = k
        while end < n and end - k < most and body[end] in allowed:
            end += 1
        return end

    while i < n:
        c = body[i]
        if c != "\\" or i + 1 >= n:
            out.append(c)
            i += 1
            continue
        e, i = body[i + 1], i + 2
        if e in _ANSI_C_ESCAPES:
            ch = _ANSI_C_ESCAPES[e]
        elif e in "01234567":
            end = digits(i, "01234567", 2)
            value, i = int(e + body[i:end], 8) & 0xFF, end
            ch, exact = chr(value), exact and value < 0x80
        elif e == "x" and body[i:i + 1] == "{":
            end = digits(i + 1, _HEX_DIGITS, n)
            value = int(body[i + 1:end] or "0", 16) & 0xFF
            i = end + (body[end:end + 1] == "}")
            ch, exact = chr(value), exact and value < 0x80
        elif e in "xuU":
            end = digits(i, _HEX_DIGITS, {"x": 2, "u": 4, "U": 8}[e])
            if end == i:
                ch = "\\" + e
            else:
                value, i = int(body[i:end], 16), end
                value = value & 0xFF if e == "x" else value
                ch = chr(value) if value <= 0x10FFFF else "\ufffd"
                exact = exact and value < 0x80
        elif e == "c" and i < n:
            x, i = body[i], i + 1
            if x == "\\" and body[i:i + 1] == "\\":
                i += 1
            ch = "\x7f" if x == "?" else chr(ord(x.upper()) & 0x1F)
            exact = exact and x.isascii()
        else:
            ch = "\\" + e
        if ch == "\0":
            break  # bash ends the text at a NUL
        out.append(ch)
    return "".join(out), exact


def _heredoc_bodies(cmd, start, delimiters):
    """Read one body per (delimiter, dash) from `cmd[start:]`: (bodies, position after the last).

    Each body is (text, fed). `text` ends at a line that holds the delimiter, spaces allowed,
    so the rules also judge the lines after a loosely written one. `fed` is the text bash feeds
    the command (leading tabs removed for `<<-`, a newline after each line), or None when the
    body ended on a line bash does not take as the delimiter.
    """
    pos, bodies = start, []
    for delim, dash in delimiters:
        lines, exact = [], True
        while pos < len(cmd):
            end = cmd.find("\n", pos)
            line = cmd[pos:] if end == -1 else cmd[pos:end]
            pos = len(cmd) if end == -1 else end + 1
            if line.strip() == delim:
                exact = (line.lstrip("\t") if dash else line) == delim
                break
            lines.append(line)
        fed = "".join((line.lstrip("\t") if dash else line) + "\n" for line in lines)
        bodies.append(("\n".join(lines), fed if exact else None))
    return bodies, pos


def _unquoted_heredoc(text):
    """The text of an unquoted heredoc after the shell's backslash processing: a backslash
    before a newline joins the lines, and one before a backslash, `$`, or a backtick is
    dropped. A body that expands anything is marked separately and never posted."""
    out, i = [], 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text) and text[i + 1] in "\\$`\n":
            out.append("" if text[i + 1] == "\n" else text[i + 1])
            i += 2
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _body_substitutions(body):
    """The $(...) and `...` bodies in an unquoted heredoc body: the shell runs them."""
    found, i = [], 0
    while i < len(body):
        if body[i] == "\\":
            i += 2
        elif body.startswith("$(", i):
            end = _closing_paren(body, i + 2)
            found.append(body[i + 2:end])
            i = end + 1
        elif body[i] == "`":
            end = _closing_backtick(body, i + 1)
            found.append(body[i + 1:end])
            i = end + 1
        else:
            i += 1
    return found


def _feeds_shell(text):
    """True when the command typed so far (`text`) is a shell, or runs one, which runs its
    heredoc as a script (`su`, `chroot /srv`, `flock /tmp/l bash`)."""
    tokens = _unwrap(_shell_words(text))
    if tokens and Path(tokens[0]).name in _SHELLS:
        return True
    return any(Path(c.words[0]).name in _SHELLS for c in _normalize(text))


def _unwrap(tokens):
    """Drop leading assignments, shell keywords, redirections, and wrappers (with their
    options)."""
    return _unwrap_parts(tokens)[1]


def _unwrap_parts(tokens):
    """(prefix, command, hidden, spliced) for the words of a simple command, as lists.

    `prefix` holds the leading assignments, shell keywords, redirections, and wrappers with
    their options; `command` the words after them. `hidden` names the wrapper whose command
    the policy cannot read. With `spliced`, `env -S <string>` put the words of its string in
    its place, so the command's words are no longer words of the line. See _unwrap_words.
    """
    prefix, command, hidden, spliced = _unwrap_words(_Words.of(tokens))
    return prefix, list(command), hidden, spliced


def _unwrap_words(tokens, assigned=None):
    """_unwrap_parts for a _Words view, with the command a _Words view of the same words.

    The words not read yet wait in an _Unread, and each step takes its words off its front,
    so the walk is linear in the words it takes (#360), and the command is a view of the words
    after them, not a copy (#375): each level of a chain of runners reads only its own words.
    `assigned`, a list, receives the assignments among the prefix words, in order: the
    `NAME=value` words, the values of `systemd-run -E` and `--setenv`, and the bare `NAME`
    of `env -u NAME` (template ADR 0048).
    """
    global _unwrap_steps
    ahead = _Unread(tokens)
    prefix, hidden, spliced, shell, assigns = [], "", False, False, False
    while ahead:
        word = ahead[0]
        _unwrap_steps += 1
        name = Path(word).name
        redirection = _LEADING_REDIRECTION.match(word)
        after_assigning, assigns = assigns, False
        if redirection:
            taken = min(2 if redirection.end() == len(word) else 1, len(ahead))
            if shell and taken == len(ahead):  # `chroot / <<EOF`: its shell reads the heredoc
                return prefix + list(ahead.rest()), _Words.of(["sh"]), hidden, spliced
            assigns = after_assigning  # the shell removes it from the program's words
        elif _assignment_word(word) or word in _KEYWORDS or (after_assigning and "=" in word):
            taken, assigns = 1, after_assigning
            if assigned is not None and word not in _KEYWORDS:
                assigned.append(word)
        elif name == "env":
            found, _, taken = _option_scan(ahead, 1, _ENV)
            if _unknown_option(found):
                hidden = f"env {_unknown_option(found)}"
                break
            # A split string without a value can only be the last word (`env -S`, `env -S;`):
            # env stops with "option requires an argument", so it adds no words (#413).
            split = [value for option, value in found
                     if option in ("-S", "--split-string") and value is not None]
            split = [_env_split(value) for value in split]
            if None in split:
                hidden = "env -S"  # env expands ${NAME}, or refuses the string (#530)
                break
            if split:
                kept = [part for option, value in found if option not in ("-S", "--split-string")
                        for part in ([option] if value is None else [option, value])]
                words = [word] + kept + [w for value in split for w in value]
                _unwrap_steps += taken + len(words)
                ahead.take(taken)
                ahead.push(words)
                spliced = True
                continue
            if assigned is not None:
                assigned.extend(value for option, value in found
                                if option in ("-u", "--unset") and value is not None)
            if taken < len(ahead) and ahead[taken] == "-":
                taken += 1  # `env -`, which is `env -i`
            assigns = True
        elif name in _WRAPPERS:
            found, _, taken = _option_scan(ahead, 1, _WRAPPER_OPTIONS.get(name, _NO_OPTIONS))
            if _unknown_option(found):
                hidden = f"{name} {_unknown_option(found)}"
                break
            assigns = name in _ASSIGNING_WRAPPERS
            if name == "timeout" and taken < len(ahead):
                # The word after the options is the duration, whatever its form (#530); one
                # the policy cannot read hides where the command begins.
                if not _DURATION.match(ahead[taken]):
                    hidden = f"timeout {ahead[taken]}"
                    break
                taken += 1
        elif name in _PREFIX_WRAPPERS:
            wrapper = _PREFIX_WRAPPERS[name]
            taken = _wrapped(wrapper, ahead, 1)
            if taken is None:
                return prefix + list(ahead.rest()), _Words.of([]), hidden, spliced
            _unwrap_steps += taken
            if assigned is not None and name == "systemd-run":
                assigned.extend(value for option, value in _option_scan(ahead, 1, wrapper)[0]
                                if option in ("-E", "--setenv") and value is not None)
            ahead.take(taken, prefix)
            if not ahead:
                return prefix, _Words.of(["sh"] if wrapper.shell else []), hidden, spliced
            if _unreadable(ahead[0]):
                hidden = name
            shell = wrapper.shell
            continue
        else:
            break
        _unwrap_steps += taken
        ahead.take(taken, prefix)
        shell = shell and bool(redirection)
    return prefix, ahead.rest(), hidden, spliced


class _Base:
    """The words of one simple command as the policy read them, which every command of a chain
    read from them shares (#375): a runner's command, the line `eval` runs, and so on, are
    _Words views of them. The words are never changed.

    What a check needs of every view is kept here, computed once for all of them: the text of
    the words in each quoting, with where each word begins (`text`), and for a test of one
    word, the next word from each index that passes it (`next_passing`)."""

    __slots__ = ("words", "texts", "nexts")

    def __init__(self, words):
        self.words, self.texts, self.nexts = words, {}, {}

    def text(self, quote):
        """(text, starts): the words, each quoted by `quote` (see _quoting) and joined by
        spaces, and the index in `text` where each word begins, then len(text) + 1."""
        if quote not in self.texts:
            quoted = list(map(_quoting(quote).__getitem__, self.words))
            starts = [0]
            starts.extend(itertools.accumulate(len(q) + 1 for q in quoted))
            self.texts[quote] = (" ".join(quoted), starts)
        return self.texts[quote]

    def next_passing(self, test):
        """The list whose entry i is the index of the first word from index i on for which
        `test(words, index)` is true, or len(words)."""
        if test not in self.nexts:
            n = len(self.words)
            found = [n] * (n + 1)
            for i in range(n - 1, -1, -1):
                found[i] = i if test(self.words, i) else found[i + 1]
            self.nexts[test] = found
        return self.nexts[test]


class _Words(collections.abc.Sequence):
    """The words `head` + base.words[start:stop] of a _Base, read as a sequence without copying
    them (#375). A slice is another view of the same words; a list or tuple added in front of
    one becomes its head. A program that runs the words after its own (`flock /l <command>`)
    hands its command on as a slice, so a chain of them shares the words of the line."""

    __slots__ = ("head", "base", "start", "stop")

    def __init__(self, head, base, start, stop):
        self.head, self.base, self.start, self.stop = head, base, start, stop

    @classmethod
    def of(cls, words):
        """`words` (a list or tuple the caller no longer changes, or a _Words) as a _Words."""
        if isinstance(words, _Words):
            return words
        return cls((), _Base(words), 0, len(words))

    def __len__(self):
        return len(self.head) + self.stop - self.start

    def __getitem__(self, k):
        h = len(self.head)
        if isinstance(k, slice):
            a, b, step = k.indices(len(self))
            if step != 1:
                return list(self)[k]
            b = max(a, b)
            return _Words(self.head[a:min(b, h)], self.base, self.start + max(a - h, 0),
                          self.start + max(b - h, 0))
        n = len(self)
        if k < 0:
            k += n
        if not 0 <= k < n:
            raise IndexError(k)
        return self.head[k] if k < h else self.base.words[self.start + k - h]

    def __iter__(self):
        yield from self.head
        # By index: islice would step over the words before `start` (#375).
        yield from map(self.base.words.__getitem__, range(self.start, self.stop))

    def __eq__(self, other):
        if not isinstance(other, (_Words, list, tuple)):
            return NotImplemented
        return len(self) == len(other) and all(map(operator.eq, self, other))

    def __hash__(self):
        return hash(tuple(self))

    def __radd__(self, other):
        if not isinstance(other, (list, tuple)):
            return NotImplemented
        return _Words(tuple(other) + tuple(self.head), self.base, self.start, self.stop)

    def __repr__(self):
        return f"_Words({list(self)!r})"

    def with_first(self, word, *more):
        """These words with the first one replaced by `word` (and the words `more` after it)."""
        if self[0] == word and not more:
            return self
        if self.head:
            return _Words((word,) + more + tuple(self.head[1:]), self.base, self.start,
                          self.stop)
        return _Words((word,) + more, self.base, self.start + 1, self.stop)

    def first_passing(self, test):
        """The index of the first word for which `test(words, index)` is true, or None. `test`
        reads that one word, and is a function of the module, so its answers are kept for the
        base (see _Base)."""
        for k in range(len(self.head)):
            if test(self.head, k):
                return k
        if self.start >= self.stop:
            return None
        j = self.base.next_passing(test)[self.start]
        return len(self.head) + j - self.start if j < self.stop else None

    def text(self, quote):
        """" ".join(map(quote, self)), as _joined writes it: the text of the base is written
        once, and each view takes a slice of it."""
        head = " ".join(map(_quoting(quote).__getitem__, self.head))
        if self.start >= self.stop:
            return head
        text, starts = self.base.text(quote)
        tail = text[starts[self.start]:starts[self.stop] - 1]
        return head + " " + tail if self.head else tail

    def finditer(self, pattern, quote):
        """The matches of `pattern` in self.text(quote), without writing that text out. Only
        for a pattern that matches inside one quoted word (no blank, anchor, or lookbehind),
        so a search of the head and of the base text between the view's bounds finds the same
        matches as a search of the whole text."""
        yield from pattern.finditer(" ".join(map(_quoting(quote).__getitem__, self.head)))
        if self.start < self.stop:
            text, starts = self.base.text(quote)
            yield from pattern.finditer(text, starts[self.start], starts[self.stop] - 1)


class _Text:
    """The text of a _Words view, `words` each quoted by `quote` and joined by spaces, written
    out only when it is read (str): a segment or raw text that each command of a chain
    shares with the others (#375)."""

    __slots__ = ("words", "quote")

    def __init__(self, words, quote):
        self.words, self.quote = words, quote

    def __str__(self):
        return self.words.text(self.quote)


def _matches(pattern, text):
    """pattern.finditer(text) for a str or a _Text (see _Words.finditer)."""
    if isinstance(text, _Text):
        return text.words.finditer(pattern, text.quote)
    return pattern.finditer(text)


def _any_word(words, test):
    """True when `test(words, index)`, a test of one word (see _Words.first_passing), is true
    for any word, read from the kept answers of a _Words view."""
    if isinstance(words, _Words):
        return words.first_passing(test) is not None
    return any(test(words, i) for i in range(len(words)))


def _next_index(words, start, test):
    """The index of the first word from `start` on for which `test(words, index)`, a test of
    one word, is true, or len(words)."""
    n = len(words)
    if start >= n:
        return n
    if isinstance(words, _Words):
        k = words[start:].first_passing(test)
        return n if k is None else start + k
    return next((i for i in range(start, n) if test(words, i)), n)


def _unreadable_word(words, i):
    return _unreadable_text(words[i])


def _ext_url_word(words, i):
    return _EXT_URL in words[i].lower()


def _parallel_assignment_word(words, i):
    return _parallel_assignment(words[i])


def _find_exec_word(words, i):
    return words[i] in _FIND_EXECS


def _find_end_word(words, i):
    """True when words[i] ends the command of a `find -exec`: `;`, or `+` after `{}`."""
    return words[i] == ";" or (words[i] == "+" and i > 0 and words[i - 1] == "{}")


def _find_end(tokens, j):
    """The index from `j` (at least 1) of the word that ends the command of a `find -exec`
    (see _find_end_word), or len(tokens). In a _Words view, a word of its head and the first
    word of its base, whose word before is in the head, are read here; past them, the view's
    word before is the base's, so the kept answers of the base serve (#375)."""
    n = len(tokens)
    if not isinstance(tokens, _Words):
        return _next_index(tokens, j, _find_end_word)
    h = len(tokens.head)
    while j < n and j <= h:
        if tokens[j] == ";" or (tokens[j] == "+" and tokens[j - 1] == "{}"):
            return j
        j += 1
    if j >= n:
        return n
    p = tokens.base.next_passing(_find_end_word)[tokens.start + j - h]
    return p - tokens.start + h if p < tokens.stop else n


# A word that a command line holds as it is: bash and the policy read it back as the same one
# word, so a line of such words is one simple command of exactly those words (#375). These
# are the characters shlex.quote leaves unquoted, so _requoted writes such a word as it is.
_PLAIN_WORD = re.compile(r"[A-Za-z0-9_@%+=:,./-]+\Z")


def _impure_word(words, i):
    return _PLAIN_WORD.match(words[i]) is None


def _line(words):
    """The command line `" ".join(words)` that eval and watch run. When every word is plain
    (_PLAIN_WORD), that line reads back as the same words, so a _Words view is handed on as it
    is: a chain of them (`eval eval ... ls`) is not written out and read again at each level
    (#375). Otherwise, the text."""
    if isinstance(words, _Words) and words and not _any_word(words, _impure_word):
        return words
    return " ".join(words)


def _line_part(line, mark):
    """A pending part (see _expanded) for a command line: text (see _pending_line), or the
    words of one simple command handed on as a _Words view (_line, and the command of
    `git bisect run`), whose raw text is _requoted's text of them (#375)."""
    if isinstance(line, _Words):
        return functools.partial(_normalize_parts, _Text(line, _requoted_word), mark, (), line)
    return _pending_line(line, mark)


class _Unread:
    """The words of a _Words view not read yet, as the option readers index a list of words
    (the next one first): `stack` holds words put in front of them (the next one last), then
    come base.words[i:stop]. Taking words moves the index; nothing is copied (#360, #375)."""

    __slots__ = ("stack", "base", "i", "stop")

    def __init__(self, words):
        self.stack = list(reversed(words.head))
        self.base, self.i, self.stop = words.base, words.start, words.stop

    def __len__(self):
        return len(self.stack) + self.stop - self.i

    def __getitem__(self, k):
        s = len(self.stack)
        if 0 <= k < s:
            return self.stack[-1 - k]
        j = self.i + k - s
        if k < 0 or j >= self.stop:
            raise IndexError(k)
        return self.base.words[j]

    def take(self, count, prefix=None):
        """Move the next `count` words to `prefix` (or drop them)."""
        s = len(self.stack)
        from_stack = min(count, s)
        if from_stack:
            if prefix is not None:
                prefix.extend(reversed(self.stack[s - from_stack:]))
            del self.stack[s - from_stack:]
        rest = count - from_stack
        if rest:
            if prefix is not None:
                prefix.extend(self.base.words[self.i:self.i + rest])
            self.i += rest

    def push(self, words):
        """Put `words` in front of the words not read yet."""
        self.stack.extend(reversed(words))

    def rest(self):
        """The words not read yet, as a _Words view."""
        return _Words(tuple(reversed(self.stack)), self.base, self.i, self.stop)


def _wrapped(wrapper, words, start):
    """Where the command a wrapper from _PREFIX_WRAPPERS runs begins in `words`, the wrapper's
    own words read from `start`: len(words) when there is none, None when its options name
    processes instead of a command."""
    found, _, i = _option_scan(words, start, wrapper)
    if any(option in wrapper.no_command for option, _ in found):
        return None
    if wrapper.operands == "number":
        return i + 1 if i < len(words) and words[i].isdigit() else i
    return min(i + wrapper.operands, len(words))


def _options(words, wrapper, permute=False):
    """(options, operands) of a wrapper's words, as getopt reads them.

    Each option is (name, value): `-x` or `--long`, and value None for a flag. Options end at
    `--`; at the first operand (getopt's `+` mode, which these programs use) or, with
    `permute`, at the end of the words.
    """
    found, operands, i = _option_scan(words, 0, wrapper, permute)
    if not operands:
        return found, words[i:]  # a view of a _Words, not a copy (#375)
    operands.extend(words[i:])
    return found, operands


def _option_scan(words, i, wrapper, permute=False):
    """(options, operands, end) of a wrapper's words from index `i` (see _options): with
    `permute`, the operands among the options; `end` is where the words after the options
    begin, past a `--` (#360). The words are any sequence that can be indexed.

    For a `complete` wrapper, an option it does not have or an ambiguous prefix ends the scan
    with (None, word) as the last option: the policy cannot tell where the command begins
    (#529, see _unknown_option)."""
    found, operands, n = [], [], len(words)
    while i < n:
        word = words[i]
        if word == "--":
            i += 1
            break
        if not word.startswith("-") or word == "-":
            if not permute:
                break
            operands.append(word)
            i += 1
            continue
        i += 1
        if wrapper.numeric and _NUMERIC_OPTION.match(word):
            found.append((word, None))  # `nice -10`
            continue
        if word.startswith("--"):
            option, equals, value = word.partition("=")
            option = _long_option(option, wrapper)
            if option is None:
                found.append((None, word))
                break
            if equals:
                found.append((option, value))
            elif option in wrapper.longs and i < n:
                found.append((option, words[i]))
                i += 1
            elif option in wrapper.optional and i < n and words[i].isdigit():
                found.append((option, words[i]))
                i += 1
            else:
                found.append((option, None))
            continue
        for k in range(1, len(word)):
            option, attached = "-" + word[k], word[k + 1:]
            if wrapper.complete and word[k] not in (
                    wrapper.letters + wrapper.attached + wrapper.flags):
                found.append((None, word))
                return found, operands, i
            if word[k] in wrapper.attached:
                found.append((option, attached or None))
                break
            if word[k] in wrapper.letters or option in wrapper.optional:
                if attached:
                    found.append((option, attached))
                elif i < n and (word[k] in wrapper.letters or words[i].isdigit()):
                    found.append((option, words[i]))
                    i += 1
                else:
                    found.append((option, None))
                break
            found.append((option, None))
    return found, operands, i


def _long_option(option, wrapper):
    """The long option that `option` names, as getopt_long reads it: itself when it is one,
    else the one it is a unique prefix of (`--comm` for `--command`), among all the wrapper's
    long options, flags included, so a flag is never read as the prefix of a longer option
    that takes a value (`sudo --login`, #529). An ambiguous prefix or an unknown option is
    None for a `complete` wrapper, and itself, read as a flag, for any other."""
    names = wrapper.longs | wrapper.optional | wrapper.long_flags
    if option in names:
        return option
    matches = [name for name in names if name.startswith(option)] if len(option) > 2 else []
    if len(matches) == 1:
        return matches[0]
    return None if wrapper.complete else option


def _unknown_option(found):
    """The word of an option _option_scan could not read (see there), or None."""
    return found[-1][1] if found and found[-1][0] is None else None


def _unreadable(word):
    """True when the policy cannot know the program a command word names: it is empty (a
    substitution), the shell expands it, or `find` fills it in (`{}`)."""
    return not word or "$" in word or "`" in word or "{}" in word


def _requoted(words):
    """A simple command whose words are `words`. A word the shell would expand stays in double
    quotes, so the posted-text parser still sees that it expands."""
    return " ".join(map(_quoting(_requoted_word).__getitem__, words))


def _requoted_word(word):
    """One word of _requoted."""
    if "$" in word or "`" in word:
        return '"' + word.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return shlex.quote(word)


def _joined(words):
    """shlex.join(words), each word quoted once per evaluation (see _quoting)."""
    return " ".join(map(_quoting(shlex.quote).__getitem__, words))


class _Quoted(dict):
    """The quoted form of each word, by `quote`, written the first time it is asked for."""

    __slots__ = ("quote",)

    def __init__(self, quote):
        super().__init__()
        self.quote = quote

    def __missing__(self, word):
        self[word] = quoted = self.quote(word)
        return quoted


def _quoting(quote):
    """The _Quoted of `quote` for this evaluation (see evaluate), or a new one. In a chain of
    runners each runner's words hold the rest of the chain, and the policy writes them out
    for each runner; with the words quoted once, the joins run at the speed of a copy (#372)."""
    kept = getattr(_lexed, "quotings", None)
    if kept is None:
        return _Quoted(quote)
    if quote not in kept:
        kept[quote] = _Quoted(quote)
    return kept[quote]


def _runner_parts(tokens):
    """(commands, scripts, hidden, runtime) for a program in _COMMAND_RUNNERS: the word lists
    it runs as commands, the strings it runs as shell scripts, why the policy cannot read one,
    and the program when it builds its commands at run time (judged as asking)."""
    name, commands, scripts, hidden, runtime = tokens[0], [], [], "", ""
    if name == "find":
        i = _next_index(tokens, 1, _find_exec_word)
        while i < len(tokens):
            j = _find_end(tokens, i + 1)
            commands.append(tokens[i + 1:j])
            i = _next_index(tokens, j + 1, _find_exec_word)
    elif name == "flock":
        found, rest = _options(tokens[1:], _FLOCK)
        scripts = [value for option, value in found if option in ("-c", "--command") and value]
        after = rest[1:]  # the lock file comes first
        if after[:1] in (["-c"], ["--command"]):
            scripts.extend(after[1:2])
        elif after and after[0].startswith("--command="):
            scripts.append(after[0].partition("=")[2])
        elif after:
            commands.append(after)
    elif name == "watch":
        found, rest = _options(tokens[1:], _WATCH)
        if rest and any(option in ("-x", "--exec") for option, _ in found):
            commands.append(rest)
        elif rest:
            scripts.append(_line(rest))  # watch runs `sh -c` on its words joined by spaces
    elif name == "parallel":
        found, rest = _options(tokens[1:], _PARALLEL)
        k = next((i for i, w in enumerate(rest) if w in _PARALLEL_SOURCES), len(rest))
        command, sources = rest[:k], rest[k:]
        values = [w for w in sources if w not in _PARALLEL_SOURCES]
        from_input = (not sources or any(w.startswith("::::") for w in sources)
                      or any(option in ("-a", "--arg-file") for option, _ in found))
        line = " ".join(command)
        runs_shell = any(Path(w).name in _SHELLS for w in line.split())
        replaced = (_PARALLEL_REPLACEMENT.search(line)
                    or any(option in _PARALLEL_REPLACE_OPTIONS for option, _ in found))
        if from_input and (not command or _unreadable(command[0]) or runs_shell
                           or not _unwrap(_shell_words(line))):
            hidden = "parallel"  # the input values become a command or a shell's script
        elif command and _unreadable(command[0]) and "{}" not in command[0]:
            hidden = "parallel"
        elif runs_shell and replaced:
            hidden = "parallel"  # a replacement string the policy does not compute
        else:
            # Values read from input are any words: `{}` stands for one, which the rules judge
            # as any word (_run_time_variants, #597).
            scripts = _parallel_lines(command, values + [_RUN_TIME_PLACEHOLDER] * from_input)
        first = line.split()[:1]
        if (any(option not in _PARALLEL_PLAIN_OPTIONS for option, _ in found)
                or sources[:1] != [":::"]
                or any(w in _PARALLEL_SOURCES for w in sources[1:])
                or not first or "{" in first[0]):
            runtime = "parallel"  # more than one value per job, or a command from a value
    elif name == "script":
        found, _ = _options(tokens[1:], _SCRIPT, permute=True)
        scripts = [value for option, value in found if option in ("-c", "--command") and value]
        if not scripts:
            commands.append(["sh"])  # the user's shell, reading this command's input
    elif name in ("su", "runuser"):
        found, rest = _options(tokens[1:], _SU)
        if rest[:1] == ["-"]:
            rest = rest[1:]  # a login shell
        scripts = [value for option, value in found
                   if option in ("-c", "--command", "--session-command") and value]
        if name == "runuser" and any(option in ("-u", "--user") for option, _ in found):
            # Without a command (its words only redirections: `runuser -u x <<A`), runuser
            # starts the user's shell, which reads the heredoc (#162).
            commands.append(["sh"] if _only_redirections(rest) else rest)
        else:
            commands.append(["sh"] + rest[1:])  # the words after the user go to its shell
    elif name == "trap":
        args = tokens[1:]
        if args[:1] == ["--"]:
            args = args[1:]
        if len(args) >= 2 and not args[0].startswith("-"):
            scripts.append(args[0])  # `trap - SIG` resets; `trap -p` and `-l` print
    return [c for c in commands if c], scripts, hidden, runtime


def _only_redirections(words):
    """True when every word is a redirection or the target of one (or there are none)."""
    i = 0
    while i < len(words):
        match = _LEADING_REDIRECTION.match(words[i])
        if not match:
            return False
        i += 2 if match.end() == len(words[i]) else 1
    return True


def _parallel_lines(command, values):
    """The command lines GNU parallel runs for its `:::` values, in every reading the policy
    cannot rule out (#162). By default parallel joins its command words with spaces, puts each
    value, shell-quoted, in place of `{}` (or after the words), and runs the line with a shell;
    with `-q` each command word stays one word. Without a command, a value is run as a command
    line. The value unquoted, and all values together, are judged too, so a reading the policy
    gets wrong can only be stricter. A run with more than one value per job (`-X`, `-n`,
    several sources) also asks, through _runner_parts."""
    line = " ".join(command)

    def joined(value):
        return line.replace("{}", value) if "{}" in line else (line + " " + value).strip()

    def per_word(value):
        if not any("{}" in w for w in command):
            return " ".join([shlex.quote(w) for w in command] + [shlex.quote(value)])
        return " ".join(shlex.quote(w.replace("{}", value)) for w in command)

    readings = [joined(v) for v in values]
    if command:
        readings += [joined(shlex.quote(v)) for v in values]
        readings += [per_word(v) for v in values]
        if len(values) > 1:
            readings += [joined(" ".join(values)),
                         joined(" ".join(shlex.quote(v) for v in values))]
        readings.append(line)
    return readings


def _here_strings(prefix):
    """The here-strings among the redirections written before the command word, as words
    _shell_script reads (`<<<text`)."""
    found = []
    for k, word in enumerate(prefix):
        match = _LEADING_REDIRECTION.match(word)
        if match and match.group().endswith("<<<"):
            text = word[match.end():] or " ".join(prefix[k + 1:k + 2])
            found.append("<<<" + text)
    return found


def _skip_options(tokens, takes_value):
    """Drop leading options; one listed in `takes_value` also drops the word after it."""
    return tokens[_skip_at(tokens, 0, takes_value):]


def _skip_at(tokens, i, takes_value):
    """The index of the first word after the options that begin at index `i` (see
    _skip_options); the words are any sequence that can be indexed (#360)."""
    n = len(tokens)
    while i < n and tokens[i].startswith("-") and tokens[i] != "-":
        if tokens[i] == "--":
            return i + 1
        i += 2 if tokens[i] in takes_value else 1
    return min(i, n)


def _strip_globals(tokens):
    """Drop the program's global options before its subcommand; return (tokens, git -C dir).

    An option git's table (_GIT_GLOBAL_OPTIONS) does not know is dropped as a flag here, so a
    rule still judges the words after it; _evaluate also judges the reading where it takes the
    next word as its value (_git_value_reading), and asks the main session or denies a
    subagent for it (_git_unknown_option, #990). docker's options are read as pflag reads them,
    clusters and attached values included (_docker_option_words, #1686)."""
    takes_value = _GLOBAL_VALUE_OPTIONS.get(tokens[0])
    if takes_value is None:
        return tokens, None
    workdir, i = None, 1
    while i < len(tokens) and tokens[i].startswith("-") and tokens[i] != "-":
        if tokens[0] == "docker":
            # A short group docker does not know counts as a flag here; _evaluate denies it
            # (_docker_unknown_option).
            i += _docker_option_words(tokens[i]) or 1
        elif tokens[i] in takes_value:
            if tokens[0] == "git" and tokens[i] == "-C" and i + 1 < len(tokens):
                workdir = os.path.join(workdir or "", tokens[i + 1])
            i += 2
        else:
            i += 1  # a flag, `--opt=value`, or `-Rowner/repo`
    return [tokens[0]] + tokens[i:], workdir


def _global_words(words):
    """The global options of the program `words` runs (global options kept), as the shell
    makes the words: those _strip_globals drops between the program and its subcommand, a
    tuple, empty when there are none. `gh` has none here: its segment keeps `-R` and `--repo`
    (#1626)."""
    words = list(words)
    if not words or words[0] == "gh" or words[0] not in _GLOBAL_VALUE_OPTIONS:
        return ()
    return tuple(words[1:len(words) - len(_strip_globals(words)[0]) + 1])


def _docker_option_words(word):
    """How many words the docker global option `word` takes, as pflag reads it (#1686): 2 when
    its value is the next word (`-H`, `--host`, `-DH`), 1 for a flag, a long option with `=`, or
    a short group whose value is attached (`-Htcp://x`, `-DHtcp://x`, `-H=x`, `-D=true`). None
    for a short group holding a letter that is none of docker's global short options
    (_DOCKER_SHORT_FLAGS, _DOCKER_SHORT_VALUES), and for a long option that is none of docker's
    global long options (_DOCKER_LONG_FLAGS, #1702): the policy cannot tell where its value
    ends."""
    return _pflag_option_words(word, _DOCKER_GLOBAL_VALUES, _DOCKER_LONG_FLAGS,
                               _DOCKER_SHORT_FLAGS, _DOCKER_SHORT_VALUES)


def _compose_option_words(word):
    """_docker_option_words for docker compose's own options before its subcommand
    (_COMPOSE_VALUES, _COMPOSE_LONG_FLAGS, _COMPOSE_SHORT_FLAGS, _COMPOSE_SHORT_VALUES,
    #1702): `-vf x.yml` takes 2 words, `-vfx.yml` and `--file=x.yml` 1, `-vX` None."""
    return _pflag_option_words(word, _COMPOSE_VALUES, _COMPOSE_LONG_FLAGS,
                               _COMPOSE_SHORT_FLAGS, _COMPOSE_SHORT_VALUES)


def _pflag_option_words(word, values, long_flags, short_flags, short_values):
    """How many words the option `word` takes as pflag reads it, from the program's tables:
    `values` holds its options that take a value, `long_flags` its long options that take
    none, and `short_flags` and `short_values` its short letters. None for an option in none
    of them (a long option by its name before `=`, a short group by each letter)."""
    if word.startswith("--"):
        name, equals, _ = word.partition("=")
        if name in values:
            return 1 if equals else 2
        return 1 if name in long_flags else None
    for k, letter in enumerate(word[1:], start=1):
        if letter in short_values:
            return 1 if k + 1 < len(word) else 2
        if letter not in short_flags:
            return None
        if word[k + 1:k + 2] == "=":
            return 1
    return 1


_DOCKER_UNKNOWN_OPTION_REASON = (
    "The policy cannot read the {} option {} before the subcommand: it is none of the "
    "program's options the policy knows (docker: -D, -v, -h, -H, -c, -l, --config, --tls...; "
    "compose: -f, -p, -v, -h, --env-file, --profile...), or a short group holding a letter "
    "that is none, so it may take the next word as its value and the policy cannot tell which "
    "word is the subcommand; write the known options out (#1686, #1702).")


def _docker_unknown_option(commands):
    """The program and the first option before the subcommand of a docker or docker compose
    command among `commands` that _docker_option_words or _compose_option_words cannot read,
    as a pair, or None (#1686, #1702). `docker compose`'s own options are read after
    docker's."""
    for c in commands:
        words = c.words
        if not words or words[0] not in ("docker", "docker-compose"):
            continue
        program, read = words[0], (_docker_option_words if words[0] == "docker"
                                   else _compose_option_words)
        i, n = 1, len(words)
        while i < n:
            while i < n and words[i].startswith("-") and words[i] != "-":
                step = read(words[i])
                if step is None:
                    return program, words[i]
                i += step
            if program != "docker" or i >= n or words[i] != "compose":
                break
            program, read, i = "docker compose", _compose_option_words, i + 1
    return None


_GIT_UNKNOWN_OPTION_REASON = (
    "The policy cannot read the git global option {} before the subcommand: git(1) does not "
    "document it, or the shell builds its name, so it may take the next word as its value "
    "and hide the subcommand from the gates; write git's documented options out (#990).")


def _git_unknown_option(commands):
    """The first word before the subcommand of a git command among `commands` that is none of
    git's global options in _GIT_GLOBAL_OPTIONS (_git_unread_global_option), read as
    _strip_globals reads the options, or None. Only the options are read, so a chain's
    commands are read once each."""
    for c in commands:
        words = c.words
        if not words or words[0] != "git":
            continue
        i, n = 1, len(words)
        while i < n and words[i].startswith("-") and words[i] != "-":
            word = words[i]
            if _git_unread_global_option(word):
                return word
            i += 2 if word in _GIT_GLOBAL_VALUE_OPTIONS else 1
    return None


def _git_value_reading(words):
    """The git command `words` (global options kept) read with each option before its
    subcommand that _GIT_GLOBAL_OPTIONS does not know and that holds no `=` taking the next
    word as its value, as an undocumented option may (`--shallow-file <file>`): those words
    left out. None when there is no such option (#990)."""
    if not words or words[0] != "git":
        return None
    new, i, n, changed = ["git"], 1, len(words), False
    while i < n and words[i].startswith("-") and words[i] != "-":
        word = words[i]
        if "=" not in word and _git_unread_global_option(word):
            i, changed = i + 2, True
            continue
        step = 2 if word in _GIT_GLOBAL_VALUE_OPTIONS else 1
        new.extend(words[i:i + step])
        i += step
    return new + list(words[i:]) if changed else None


def _git_value_readings(commands):
    """A _Command for each git command among `commands` that has a reading by
    _git_value_reading, so the rules and the push checks judge it both ways: the strictest
    decision of the two stands (#990)."""
    found = []
    for c in commands:
        new = _git_value_reading(c.words)
        if new is not None:
            stripped, workdir = _strip_globals(new)
            found.append(_Command(tuple(new), _joined(stripped), workdir, c.prefix, c.raw,
                                  assignments=c.assignments))
    return found


def _shell_script(tokens):
    """The script a shell runs from its arguments (`sh -c`, a here-string), or None."""
    if not tokens or Path(tokens[0]).name not in _SHELLS:
        return None
    for idx, tok in enumerate(tokens[1:], start=1):
        if tok.startswith("<<<"):  # here-string: the shell runs it as a script
            return tok[3:] or " ".join(tokens[idx + 1:idx + 2])
    for idx, tok in enumerate(tokens[1:-1], start=1):
        if tok.startswith("-") and not tok.startswith("--") and "c" in tok:
            return tokens[idx + 1]
    return None


def _shell_words(raw):
    """The words of one simple command after brace expansion and quote removal, as the shell
    makes them (#156). Text the policy cannot parse falls back to a plain split."""
    words = _lex(raw)
    if words is None:
        return raw.replace('"', " ").replace("'", " ").split()
    return [word[0] for word in words]


def _env_split(value):
    """The words GNU env makes of the string of `env -S` (coreutils 9.4, #530), or None when
    env refuses it or the policy cannot read it.

    Spaces, tabs, newlines, carriage returns, vertical tabs and form feeds outside quotes end
    a word. Single quotes keep everything but `\\\\` and `\\'`; outside them, a backslash starts
    an escape (_ENV_ESCAPES), `\\_` ends a word (a space inside double quotes), and `\\c` ends
    the string (refused inside double quotes). A `#` that begins a word outside quotes ends
    the string. Any other escape, a trailing backslash, or an open quote is refused by env.
    A `$` is None: env expands `${NAME}` (and `\\$` is kept None with it, as _unwrap_words
    reads any `$` in the string). An empty word, or a `#` after an empty quoted part, is None:
    which of them env keeps is not modelled."""
    if "$" in value:
        return None
    words, word, quoted, sq, dq, i, n = [], [], False, False, False, 0, len(value)

    def end():
        if word or quoted:
            if not word:
                return False
            words.append("".join(word))
        word.clear()
        return True

    while i < n:
        c = value[i]
        if c in " \t\n\r\v\f" and not (sq or dq):
            if not end():
                return None
            quoted = False
        elif c == "'" and not dq:
            sq, quoted = not sq, True
        elif c == '"' and not sq:
            dq, quoted = not dq, True
        elif c == "#" and not (sq or dq) and not word:
            if quoted:
                return None
            break
        elif c == "\\":
            following = value[i + 1] if i + 1 < n else ""
            if sq:
                if following in ("\\", "'"):
                    word.append(following)
                    i += 1
                else:
                    word.append(c)
            elif following == "_" and not dq:
                if not end():
                    return None
                quoted, i = False, i + 1
            elif following == "_":
                word.append(" ")
                i += 1
            elif following == "c" and not dq:
                break
            elif following in _ENV_ESCAPES:
                word.append(_ENV_ESCAPES[following])
                i += 1
            else:
                return None  # `\c` in double quotes, a trailing backslash, an unknown escape
        else:
            word.append(c)
        i += 1
    if sq or dq or not end():
        return None
    return words


# A sequence expression of a brace expansion: `{1..9}`, `{-01..10..3}`, `{a..z..2}`.
_BRACE_NUMBERS = re.compile(r"([+-]?\d+)\.\.([+-]?\d+)(?:\.\.([+-]?\d+))?\Z")
_BRACE_LETTERS = re.compile(r"([A-Za-z])\.\.([A-Za-z])(?:\.\.([+-]?\d+))?\Z")
# The most words the policy expands one simple command into; past it, it cannot parse it.
_BRACE_LIMIT = 10000
# The deepest nesting of braces it reads, and the most characters it writes expanding the
# braces of one simple command; past either, it cannot parse the command.
_BRACE_DEPTH = 32
_BRACE_CHARACTERS = 1_000_000
# A word that is a redirection (`<<<{a,b}`, `2>{x,y}`): bash does not brace-expand its target.
_REDIRECTION = re.compile(r"\d*[<>]")


def _lex(raw):
    """The words bash makes of one simple command (`raw`, quotes kept), or None when it cannot
    parse it (an unclosed quote, a trailing backslash, too many words). See _lex_words."""
    try:
        return _lex_words(raw)
    except OverflowError:
        return None


def _braces_overflow(raw):
    """True when the braces of one simple command expand past the policy's limits
    (_BRACE_LIMIT, _BRACE_DEPTH, _BRACE_CHARACTERS): it cannot know the words bash runs."""
    try:
        _lex_words(raw)
    except OverflowError:
        return True
    return False


def _lex_words(raw):
    """The words bash makes of one simple command (`raw`, quotes kept), or None when it cannot
    parse it (an unclosed quote, a trailing backslash). Raises OverflowError when its braces
    expand past the policy's limits.

    Each word is (text, expands, shape, quoted) as _word_shapes describes it, after bash's
    brace expansion and quote removal (#156). A `{` or `}` that forms no expansion is an
    ordinary character (`x{}`, `{owner}`); leading assignments (`X={a,b} cmd`) are not
    expanded, as in bash. An unquoted `#` that begins a word starts a comment, which ends at
    the newline.

    During an evaluation the words of each `raw` are kept (see evaluate), so a command is
    lexed once however many checks read it; each caller gets its own list (#342).
    """
    kept = getattr(_lexed, "words", None)
    if kept is not None and kept.get(raw, _NOT_KEPT) is not _NOT_KEPT:
        words = kept[raw]
        if words is _OVERFLOWED:
            raise OverflowError("brace expansion")
        return None if words is None else list(words)
    lexing, words = _Lexing(), None
    try:
        scanned = _lex_scan(raw, lexing)
        reading = getattr(_lexed, "reading", None)
        if reading is not None and (lexing.quote or lexing.constructs):
            reading.opened.add(raw)  # it ends open (see _Reading)
        if scanned:
            expansion = _Expansion()
            for word in lexing.words:
                _expand_word(expansion, word)
            words = expansion.found
    except OverflowError:
        if kept is not None:
            kept[raw] = _OVERFLOWED
        raise
    if kept is not None:
        kept[raw] = words
        return None if words is None else list(words)
    return words


class _Reading:
    """How the current evaluation reads the constructs bash reads to their matching bracket
    (_track_construct, #974, #1026), kept per thread in `_lexed.reading`.

    `tracked`: _split and _lex_scan follow the constructs; evaluate judges a line first so.
    `changed`: following the constructs changed how some text of the line was read, at any
    of the only places where a tracked reading departs from an untracked one: a construct
    was open (_track_construct), a `$((...))` body was read as `((...))`, or a text was made
    `lenient`. evaluate then judges the line again with `tracked` False, which reads it
    exactly as the policy did before #974, and keeps the stricter decision: by construction
    no line is judged less strictly than without constructs, whatever the tracked reading
    gets wrong (#1026). A line that changes nothing is judged once: its tracked reading is
    the untracked one, with only the open-line rule added. `open_end`: with `tracked`, a
    line (one _split reads, a substitution or shell
    input included) or one of its simple commands (as _lex_words reads it, `opened`) ended
    with a quote, a construct, a `$(`, a backtick, or a `$'` still open: bash cannot parse
    it, so the line is unreadable, and the main session is asked and a subagent denied.
    `lenient`: the texts whose end state says nothing about this line, and their segments:
    the body of a `$(` (never a `$((`) whose `)` _closing_paren did not find and in which
    a heredoc or comment may hold the quote that hid a later `)` (_hidden_close), and a
    value a program runs later (_judged: an
    alias, a git setting, a variable), which its own rules judge.

    The shared guard (#1058): with `tracked`, _split records in `unmodelled` the first
    construct of the line it may read otherwise than bash (see _unmodelled), and in `hides`
    whether that reading may hide whole commands (a quote or a substitution's end) rather
    than move words between them. `differs`: an operator inside a construct was read as one,
    or a `$(` body ended where bash does not end it (_substitution_end); evaluate then judges
    the line again with `bash`, a tracked reading that keeps such an operator in its word and
    ends such a body where bash ends it."""

    __slots__ = ("tracked", "changed", "open_end", "lenient", "opened", "unmodelled", "hides",
                 "differs", "bash")

    def __init__(self, tracked, bash=False):
        self.tracked, self.changed, self.open_end = tracked, False, False
        self.lenient, self.opened = set(), set()
        self.unmodelled, self.hides, self.differs, self.bash = None, False, False, bash

    def flag(self, construct, hides):
        """Record `construct` (as a reason names it) as one the policy may read otherwise
        than bash, keeping the first one found."""
        if self.unmodelled is None:
            self.unmodelled = construct
        self.hides |= hides


# The words of each simple command lexed during the current evaluation, per thread (an
# abandoned evaluation may still run in its worker), and the mark of one that overflowed.
_lexed = threading.local()
_OVERFLOWED = object()
_NOT_KEPT = object()


class _Lexing:
    """Where _lex_scan stopped reading a simple command: the next index `i`, the words read
    (each [expands, chars, braces]: whether the shell expands part of it, its (char, quoted)
    list, and its count of unquoted `{` and `}`), the word being read (`current`, or None),
    the open `quote`, the brackets open in an array subscript (`depth`), whether every word
    so far is an assignment or a reserved word (`assignable`), the word known not to open a
    subscript (`plain`, see _subscript_opens), why it stopped early (`paused`), and the
    constructs open (`constructs`, see _track_construct, or None)."""

    __slots__ = ("i", "words", "current", "quote", "depth", "assignable", "plain", "paused",
                 "constructs")

    def __init__(self):
        self.i, self.words, self.current, self.quote = 0, [], None, None
        self.depth, self.assignable, self.plain, self.paused = 0, True, None, None
        self.constructs = None


def _lex_scan(raw, lexing, final=True):
    """Read `raw` from `lexing.i` into the words of `lexing` (see _Lexing). Returns False
    when bash cannot parse it (an unclosed quote, a trailing backslash), else True.

    `final` reads to the end of the command. Without it, `raw` is the command so far and more
    may follow, so the scan stops before a step that reads past its end, and `paused` says
    why: "char" (the last character, a `\\` or one that may open a construct such as `$`,
    depends on the next), "comment" (a comment with no newline yet), or "ansi" (a `$'...'`
    not closed yet). Each step reads at most one character after its own otherwise, so the
    words read so far are those of any longer command (#356).

    The constructs bash reads to their matching bracket (`${...}`, `$[...]`, `((...))`, an
    extglob group) are followed as _split follows them (_track_construct, on the same
    characters: neither a backslash nor the character it escapes, nor the second character
    of `$#` or the body of `$'...'`): a `#` inside one starts no comment, so no word after
    it is dropped (#974). A blank inside one still ends a word, so where bash reads one word
    the lexer reads more, never fewer.
    """
    global _lex_steps
    words, current, quote, i, n = lexing.words, lexing.current, lexing.quote, lexing.i, len(raw)
    depth, assignable, plain = lexing.depth, lexing.assignable, lexing.plain
    constructs, escaped = lexing.constructs, -1  # escaped: the index a backslash quotes
    reading = getattr(_lexed, "reading", None)
    tracked = reading is None or reading.tracked
    _lex_steps += n - i
    stop = n - 1 if not final and raw[-1:] in (_LEX_PAUSES if tracked else _BASE_PAUSES) else n
    paused = "char" if stop < n else None
    while i < stop:
        c = raw[i]
        if quote == "'":
            if c == "'":
                quote = None
            else:
                current[1].append((c, True))
            i += 1
            continue
        if c == "\\":
            escaped = i + 1
        elif tracked and i != escaped and (constructs is not None or c in _CONSTRUCT_STARTS):
            constructs = _track_construct(constructs, raw, i, quote)
            if constructs is not None and reading is not None:
                reading.changed = True  # a construct is open (see _Reading)
        if quote == '"':
            if c == "\\" and i + 1 < n and raw[i + 1] in '"\\$`\n':
                if raw[i + 1] != "\n":  # a backslash-newline joins the lines
                    current[1].append((raw[i + 1], True))
                i += 2
                continue
            if c == '"':
                quote = None
            else:
                current[0] |= (c == "$" and bool(_EXPANSION_START.match(raw, i + 1))) or c == "`"
                current[1].append((c, True))
            i += 1
            continue
        if c in " \t\r\n" and depth:
            current[1].append((c, False))  # a blank inside a subscript stays in the word
            i += 1
            continue
        if c in " \t\r\n":
            if current is not None:
                assignable = _still_assignable(assignable, current[1])
                words.append(current)
                current = None
            i += 1
            continue
        if c == "\\" and raw[i + 1:i + 2] == "\n":
            i += 2
            continue
        if c == "#" and not depth and constructs is None and (
                current is None or current[1][-1] in (("<", False), (">", False))):
            end = raw.find("\n", i)  # a comment, as _split reads it
            if end == -1 and not final:
                paused = "comment"
                break
            i = n if end == -1 else end
            continue
        if current is None:
            current = [False, [], 0]
        if c == "$" and raw[i + 1:i + 2] in _SPECIAL_PARAMETERS:
            current[0] = True
            current[1].extend((ch, False) for ch in raw[i:i + 2])
            i += 2
            continue
        if c == "$" and raw[i + 1:i + 2] == "'":
            end, closed = _ansi_c_end(raw, i)
            if not closed:
                if not final:
                    paused = "ansi"
                    break
                lexing.quote = "'"  # still open at the end
                return False
            text, exact = _ansi_c(raw[i + 2:end - 1])
            current[0] |= not exact
            current[1].append(("", True))  # keeps `$''` a word
            current[1].extend((ch, True) for ch in text)
            i = end
            continue
        if c in "'\"":
            quote = c
            current[1].append(("", True))  # keeps `""` a word
        elif c == "\\":
            if i + 1 >= n:
                return False
            current[1].append((raw[i + 1], True))
            i += 2
            continue
        else:
            current[0] |= (c == "$" and bool(_EXPANSION_START.match(raw, i + 1))) or c == "`"
            if c == "[":
                # Once a word does not open a subscript, no later `[` of it does: it is no
                # NAME from then on, and `assignable` holds until it ends.
                if depth:
                    depth += 1
                elif current is not plain:
                    if _subscript_opens(assignable, current):
                        depth += 1
                    else:
                        plain = current
            elif c == "]" and depth:
                depth -= 1
            elif c in "{}":
                current[2] += 1
            current[1].append((c, False))
        i += 1
    lexing.i, lexing.current, lexing.quote, lexing.constructs = i, current, quote, constructs
    lexing.depth, lexing.assignable, lexing.plain, lexing.paused = depth, assignable, plain, (
        paused if i < n else None)
    if not final:
        return True
    if quote:
        return False
    if current is not None:
        words.append(current)
        lexing.current = None
    return True


class _Expansion:
    """The words bash makes of the lexed words of a simple command so far (`found`, see
    _lex_words), and what the next word's expansion depends on: whether every word so far
    is an assignment, the characters brace expansion may still write, and whether any word
    was brace expanded (see _expand_word)."""

    __slots__ = ("found", "assigning", "budget", "any_braced")

    def __init__(self):
        self.found, self.assigning, self.budget, self.any_braced = [], True, [
            _BRACE_CHARACTERS], False


class _Shape(str):
    """The shape of a word that holds a zero-length quoted entry (`""`, `''`, `$''`, see
    _lex_scan), which gives the shape one character more than the word for each. `aligned`
    is the same shape without those entries, one character per character of the word, so an
    index of it is an index of the word (second review of PR #1312)."""

    def __new__(cls, shape, aligned):
        self = super().__new__(cls, shape)
        self.aligned = aligned
        return self


def _expand_word(expansion, word):
    """Add to `expansion` the words bash makes of one lexed word ([expands, chars, braces],
    see _Lexing): its brace expansion, unless it is a leading assignment or a redirection.
    Raises OverflowError past the policy's limits."""
    expands, chars = word[0], word[1]
    expansion.assigning = expansion.assigning and _assignment_chars(chars)
    if expansion.assigning or _REDIRECTION.match("".join(c if not q else "q" for c, q in chars)):
        expanded = [chars]
    else:
        expanded = _brace_expand(chars, expansion.budget)
    braced = expanded != [chars]
    expansion.any_braced = expansion.any_braced or braced
    found = expansion.found
    for each in expanded:
        if braced and not each:
            continue  # bash removes an unquoted empty word (`{a,}`)
        shape = "".join("q" if q else c for c, q in each)
        if "$q" in shape:  # a `$` a quoted character follows opens no expansion
            shape = "".join("q" if q or (c == "$" and k + 1 < len(each) and each[k + 1][1])
                            else c for k, (c, q) in enumerate(each))
        if any(not c for c, _ in each):
            shape = _Shape(shape, "".join(s for s, (c, _) in zip(shape, each) if c))
        found.append(("".join(c for c, _ in each), expands or braced, shape,
                      any(q for _, q in each)))
    if expansion.any_braced and len(found) > _BRACE_LIMIT:
        raise OverflowError("brace expansion")


def _assignment_chars(chars):
    """True when a word (a list of (char, quoted)) is an assignment (see _assignment_end):
    its name, brackets, and `=` unquoted; only the subscript may be quoted."""
    text = "".join(c for c, _ in chars)
    end = _assignment_end(text)
    if end is None:
        return False
    name = _NAME.match(text).end()
    close = text.rfind("]", 0, end) if text[name:name + 1] == "[" else -1
    offset = 0
    for c, q in chars:
        if offset > end:
            break
        inside = name < offset < close or (not c and name < offset <= close)
        if q and not inside:
            return False
        offset += len(c)
    return True


def _subscript_opens(assignable, current):
    """True when an unquoted `[` after `current` (the word being read, a list of (char,
    quoted)) opens an array subscript: `current` is an unquoted NAME, and `assignable` (every
    word before it is an assignment or a reserved word). bash then reads to the matching `]`
    as one word, blanks and control operators included (parse.y, read_token_word)."""
    return (assignable and current is not None and all(not q for _, q in current[1])
            and bool(_NAME.fullmatch("".join(c for c, _ in current[1]))))


def _still_assignable(assignable, chars):
    """True when the words so far, ending with `chars` (a list of (char, quoted)), are each an
    assignment or an unquoted reserved word."""
    return assignable and (_assignment_chars(chars) or (
        all(not q for _, q in chars) and "".join(c for c, _ in chars) in _KEYWORDS))


class _Subscripts:
    """Whether an unquoted `[` that _split reads after a name opens an array subscript, for one
    simple command read left to right (#356).

    `state(buf)`, for the fragments `buf` of the command so far, is (opens, settled): `opens`
    when the `[` begins an array subscript (see _subscript_opens), `settled` when a word
    already ends the assignments, so no later `[` of the command can open one. Both are what
    the words of `"".join(buf) + "[ ]="` show (see _lex_words): the `[` opens when the last
    word ends in `[ ]=`, and the assignments end at any word but the last two that is neither
    an assignment nor a reserved word; a command bash cannot parse opens nothing, and one
    whose braces expand past the limits settles.

    buf only grows between two calls, so each call lexes and expands only the words completed
    since the last one, and reads the `[ ]=` from where the lexer stands; the work is linear
    in the command, where lexing it all again at each `[` took time quadratic in one word.
    """

    _CLOSE = (False, [("]", False), ("=", False)], 0)  # the word `]=` after an unopened `[`
    _OPEN = [("[", False), (" ", False), ("]", False), ("=", False)]

    def __init__(self):
        self.lexing, self.expansion = _Lexing(), _Expansion()
        self.fed, self.rest = 0, ""  # the fragments read, and the text not yet lexed
        self.expanded, self.overflow = 0, False  # the words expanded, and whether one overflowed
        self.checked, self.first_bad = 0, None  # see _settled
        self.memo = None  # see _unopened

    def state(self, buf):
        lexing = self.lexing
        if len(buf) > self.fed:
            raw = self.rest + "".join(buf[self.fed:])
            self.fed = len(buf)
            lexing.i = 0
            _lex_scan(raw, lexing, final=False)
            # A comment with no newline yet ends at a later one: only its `#` need be kept.
            self.rest = "#" if lexing.paused == "comment" else raw[lexing.i:]
            words = lexing.words
            while self.expanded < len(words) and not self.overflow:
                try:
                    _expand_word(self.expansion, words[self.expanded])
                except OverflowError:
                    self.overflow = True
                self.expanded += 1
        if lexing.quote or lexing.paused == "ansi":
            return False, False  # `[ ]=` leaves the quote open: bash cannot parse the command
        current = lexing.current
        if lexing.paused or (current is None and lexing.depth):
            return self._read_on()
        if current is None:
            return self._answer([(False, [("[", False)], 0), self._CLOSE])
        if lexing.depth or (current is not lexing.plain
                            and _subscript_opens(lexing.assignable, current)):
            current[1].extend(self._OPEN)
            try:
                return self._answer([current])
            finally:
                del current[1][-len(self._OPEN):]
        lexing.plain = current
        return self._unopened(current)

    def _read_on(self):
        """The state when the lexer stopped before the end (see _lex_scan): lex the rest and
        `[ ]=` on a copy of the word being read."""
        lexing, copy = self.lexing, _Lexing()
        current = lexing.current
        copy.quote, copy.depth, copy.assignable = lexing.quote, lexing.depth, lexing.assignable
        if lexing.constructs is not None:
            copy.constructs = [list(frame) for frame in lexing.constructs]
        if current is not None:
            copy.current = [current[0], list(current[1]), current[2]]
            copy.plain = copy.current if lexing.plain is current else None
        if not _lex_scan(self.rest + "[ ]=", copy):
            return False, False
        return self._answer(copy.words)

    def _unopened(self, current):
        """The state when the `[` does not open a subscript: the words are those before,
        the word being read with the `[`, and `]=`."""
        if current[2] and not self.overflow and self.memo is not None:
            # The same word, longer, with no new brace: its expansions are the same words,
            # each longer by what was added before the `[`, so each that was an assignment
            # still is; that adds len(word added) characters per word to the budget.
            word, braces, expanded, budget, per, length = self.memo
            if (word is current and braces == current[2] and expanded == self.expanded
                    and budget - per * (len(current[1]) - length) >= 0):
                return False, self._settled(len(self.expansion.found))
        current[1].append(("[", False))
        try:
            opens, settled = self._answer([current, self._CLOSE])
            if current[2] and not settled:
                self.memo = (current, current[2], self.expanded, self._budget, self._per,
                             len(current[1]) - 1)
            return opens, settled
        finally:
            current[1].pop()

    def _answer(self, extra):
        """(opens, settled) for the words expanded so far followed by `extra`, the lexed
        words after them. A word with no unquoted brace expands to itself, so its
        assignment is read only when a later word in `extra` needs it."""
        if self.overflow:
            return False, True
        expansion = self.expansion
        known = len(expansion.found)
        budget, assigning, any_braced = [expansion.budget[0]], expansion.assigning, (
            expansion.any_braced)
        pending, words, self._per = [], [], 0
        for _, chars, braces in extra:
            if braces:
                for earlier in pending:
                    assigning = assigning and _assignment_chars(earlier)
                pending = []
                assigning = assigning and _assignment_chars(chars)
                if assigning or _REDIRECTION.match(
                        "".join(c if not q else "q" for c, q in chars)):
                    expanded = [chars]
                else:
                    try:
                        expanded = _brace_expand(chars, budget)
                    except OverflowError:
                        return False, True
                    self._per = len(expanded)
                braced = expanded != [chars]
                any_braced = any_braced or braced
                words.extend(each for each in expanded if each or not braced)
            else:
                pending.append(chars)
                words.append(chars)
            if any_braced and known + len(words) > _BRACE_LIMIT:
                return False, True
        self._budget = budget[0]
        total = known + len(words)
        if not total:
            return False, False
        if words:
            last = [c for c, _ in words[-1][-8:] if c]  # each is one character or ""
            opens = "".join(last).endswith("[ ]=") if len(last) >= 4 else (
                "".join(c for c, _ in words[-1]).endswith("[ ]="))
        else:
            opens = expansion.found[-1][0].endswith("[ ]=")
        if opens:
            return True, False
        if self._settled(total - 2):
            return False, True
        for each in words[:max(0, total - 2 - known)]:
            text = "".join(c for c, _ in each)
            if not (_assignment_word(text) or text in _KEYWORDS):
                return False, True
        return False, False

    def _settled(self, count):
        """True when one of the first `count` words expanded so far is neither an assignment
        nor a reserved word. Each word is read once: `first_bad` is the first such word."""
        found = self.expansion.found
        if self.first_bad is None:
            for k in range(self.checked, len(found)):
                if not (_assignment_word(found[k][0]) or found[k][0] in _KEYWORDS):
                    self.first_bad = k
                    break
            self.checked = len(found)
        return self.first_bad is not None and self.first_bad < count


def _brace_expand(chars, budget=None):
    """Bash's brace expansion of one word, a list of (char, quoted): the list of words it
    makes, or [chars] when it holds none. Raises OverflowError past _BRACE_LIMIT words, past
    _BRACE_DEPTH nested braces, or once it has written more than `budget[0]` characters
    (a one-item list shared by the words of a command; default _BRACE_CHARACTERS).

    An expansion is an unquoted `{` (not `${`) and its matching unquoted `}` with an unquoted
    `,` between them at its own depth, or a sequence expression. The text before it, each
    alternative (expanded in turn), and the expanded text after it make the words. The braces
    are matched in one pass, so the time is linear in the word and in the words it makes.
    """
    pairs = _brace_pairs(chars)
    if not pairs:
        return [chars]
    words = _brace_range(chars, 0, len(chars), pairs,
                         [_BRACE_CHARACTERS] if budget is None else budget)
    return [chars] if words == [chars] else words


def _brace_pairs(chars):
    """{index of each unquoted `{` that has a matching unquoted `}`: (index of that `}`,
    indexes of the unquoted commas at its own depth)}, found in one pass.

    Raises OverflowError when the pairs nest deeper than _BRACE_DEPTH.
    """
    global _brace_steps
    _brace_steps += 2 * len(chars)  # its two loops
    pairs, stack = {}, []
    for k, item in enumerate(chars):
        if item[1]:
            continue
        if item[0] == "{":
            stack.append((k, []))
        elif item[0] == "}" and stack:
            start, commas = stack.pop()
            pairs[start] = (k, commas)
        elif item[0] == "," and stack:
            stack[-1][1].append(k)
    closes, depth = {close for close, _ in pairs.values()}, 0
    for k in range(len(chars)):
        if k in pairs:
            depth += 1
            if depth > _BRACE_DEPTH:
                raise OverflowError("brace nesting")
        elif k in closes:
            depth -= 1
    return pairs


def _brace_range(chars, lo, hi, pairs, budget):
    """The words brace expansion makes of chars[lo:hi], read left to right: each expansion
    multiplies the words so far by its alternatives. Recurses only into an alternative, so
    no deeper than _BRACE_DEPTH."""
    global _brace_steps
    _brace_steps += hi - lo + 1  # i only moves forward, from lo to hi
    words, start, i = [[]], lo, lo
    while i < hi:
        if chars[i] != ("{", False):
            i += 1
            continue
        pair = pairs.get(i)
        if i > 0 and chars[i - 1] == ("$", False):  # `${...}` is a parameter expansion
            if pair is None:
                break
            i = pair[0] + 1
            continue
        if pair is None:
            i += 1
            continue
        close, commas = pair
        if commas:
            bounds = [i] + commas + [close]
            alternatives = []
            for a, b in zip(bounds, bounds[1:]):
                alternatives.extend(_brace_range(chars, a + 1, b, pairs, budget))
        else:
            sequence = _brace_sequence(chars[i + 1:close])
            if sequence is None:
                i += 1
                continue
            alternatives = [[(c, False) for c in text] for text in sequence]
        words = _brace_append(words, [chars[start:i]], budget)
        words = _brace_append(words, alternatives, budget)
        start = i = close + 1
    return _brace_append(words, [chars[start:hi]], budget)


def _brace_append(words, alternatives, budget):
    """Each word followed by each alternative, charged to `budget` before it is written."""
    if len(alternatives) == 1:
        piece = alternatives[0]
        if piece:
            _brace_charge(budget, len(words) * len(piece))
            for word in words:
                word.extend(piece)
        return words
    if len(words) * len(alternatives) > _BRACE_LIMIT:
        raise OverflowError("brace expansion")
    _brace_charge(budget, len(alternatives) * sum(map(len, words))
                  + len(words) * sum(map(len, alternatives)))
    return [word + alternative for word in words for alternative in alternatives]


def _brace_charge(budget, cost):
    global _brace_steps
    budget[0] -= cost
    if budget[0] < 0:
        raise OverflowError("brace expansion")
    _brace_steps += cost  # written only once charged


def _brace_sequence(chars):
    """The words of the sequence expression `chars` (between the braces), or None."""
    global _brace_steps
    _brace_steps += len(chars)
    if any(q for _, q in chars):
        return None
    text = "".join(c for c, _ in chars)
    numbers, letters = _BRACE_NUMBERS.match(text), _BRACE_LETTERS.match(text)
    match = numbers or letters
    if not match:
        return None
    first, last = ((int(match.group(1)), int(match.group(2))) if numbers
                   else (ord(match.group(1)), ord(match.group(2))))
    step = abs(int(match.group(3) or 1)) or 1
    if abs(last - first) // step + 1 > _BRACE_LIMIT:
        raise OverflowError("brace sequence")
    values = range(first, last + (1 if last >= first else -1), step if last >= first else -step)
    _brace_steps += len(values)
    if letters:
        return [chr(v) for v in values]
    # A bound written with a leading zero pads every number to the longer bound's width.
    width = (max(len(match.group(1)), len(match.group(2)))
             if any(re.match(r"[+-]?0\d", g) for g in match.group(1, 2)) else 0)
    return [f"{v:0{width}d}" for v in values]


def _normalize(raw, mark=False, heredocs=()):
    """Return the _Commands for one simple command (with those of sh -c, eval, here-strings,
    and the commands a wrapper runs).

    `heredocs` are the bodies the command reads (see _split); a shell or `eval` run inside it
    reads none of them as its own.
    """
    return _expanded(_normalize_parts(raw, mark, heredocs))


def _expanded(parts):
    """The _Commands that `parts` stand for, in order.

    A part is a list of _Commands, or a pending part: a function of no arguments that returns
    more parts, in their place. A command that runs another (a runner, `eval`, `sh -c`, a git
    subcommand that runs a command) leaves the other one pending, and this loop expands it, so
    a chain of them (`flock /l flock /l ... ls`) takes no recursion as deep as the chain: the
    pending parts wait on a list (#372). Substitutions are still read by recursion, as deep as
    they nest (see _commands).
    """
    found, stack = [], [iter(parts)]
    while stack:
        part = next(stack[-1], None)
        if part is None:
            stack.pop()
        elif isinstance(part, list):
            found.extend(part)
        else:
            stack.append(iter(part()))
    return found


def _normalize_parts(raw, mark, heredocs, words=None):
    """The parts (see _expanded) of the _Commands of one simple command (see _normalize).

    `words`, when given, are the words of `raw`, which is then a _Text, _requoted's text of
    them: a runner hands its command on so, and the words are not lexed again, so a chain of
    runners is lexed once, not once per runner (#372). The words are a _Words view of the
    words of the line, and each command's segment and raw text a _Text of a view, so no level
    of a chain copies the words after it (#375)."""
    if words is None:
        words = _shell_words(raw)
    assigned = []
    prefix, tokens, hidden, spliced = _unwrap_words(_Words.of(words), assigned)
    if not tokens:
        # A line of assignments alone still sets what a later command runs (`PAGER=x; ...`).
        return _setting_parts(prefix, [], raw, mark)
    if spliced and not hidden:
        words = prefix + tokens
        return [functools.partial(_normalize_parts, _Text(words, _requoted_word), mark,
                                  heredocs, words)]

    tokens = tokens.with_first(Path(tokens[0]).name)
    if tokens[0].startswith(_GIT_HELPER) and len(tokens[0]) > len(_GIT_HELPER):
        # git runs `git <sub>` as the program git-<sub> in its exec path, and that program run
        # by its path (`$(git --exec-path)/git-push`) does what `git <sub>` does (#440).
        tokens = tokens.with_first("git", tokens[0][len(_GIT_HELPER):])
    script = _shell_script([tokens[0]] + _here_strings(prefix) + tokens[1:])
    # A command run from a string or by a runner inherits these assignments (template ADR
    # 0048).
    if script is not None:
        return (_inherit([_pending_line(script, mark)], assigned)
                + _setting_parts(prefix, [], raw, mark))
    if tokens[0] == "eval":
        # `eval -- text` runs `text`: bash's eval takes one leading `--` (#264).
        line = _line(tokens[2:] if tokens[1:2] == ["--"] else tokens[1:])
        # A line of plain words assigns no variable named by an expansion.
        evaluated = [] if isinstance(line, _Words) else _eval_assignments(line, raw, mark)
        return (_inherit([_line_part(line, mark)], assigned) + [evaluated]
                + _setting_parts(prefix, [], raw, mark))
    settings = _setting_parts(prefix, tokens, raw, mark)
    inner, runtime = [], ""
    if tokens[0] in _COMMAND_RUNNERS:
        commands, scripts, hidden, runtime = _runner_parts(tokens)
        for words in commands:
            if _unreadable(words[0]):
                hidden = hidden or tokens[0]
            else:
                words = _Words.of(words)
                inner.append(functools.partial(_normalize_parts, _Text(words, _requoted_word),
                                               mark, (), words))
        inner.extend(_line_part(line, mark) for line in scripts)
        inner = _feed(_inherit(inner, assigned), _runner_slots(prefix, tokens[0]))
    if tokens[0] == "gh":
        # Rules see `gh <command> <subcommand> <arguments>`, with gh's own aliases resolved,
        # wherever the options stand; the words keep their places for the posted-text parser.
        tokens = list(tokens)
        path, positions = _gh_command(tokens[1:])
        for name, k in zip(path, positions):
            tokens[k + 1] = name
        stripped, workdir = ["gh"] + path + [w for k, w in enumerate(tokens[1:])
                                             if k not in positions], None
        tokens = tuple(tokens)
    else:
        stripped, workdir = _strip_globals(tokens)
    # shlex.join keeps a quoted argument such as a path with spaces as one token.
    segment = _Text(stripped, shlex.quote) if isinstance(stripped, _Words) else _joined(stripped)
    return [[_Command(tokens, segment, workdir, tuple(prefix), raw, heredocs, hidden,
                      runtime, assignments=tuple(assigned))]] + inner + settings


# The name of a git command's program in git's exec path, `git-<subcommand>` (#440).
_GIT_HELPER = "git-"


def _pending_line(text, mark):
    """A pending part (see _expanded) for the _Commands of the command line `text`."""
    return functools.partial(_commands, text, mark, True)


# ---- Commands in git configuration and the environment (#199, template ADR 0013) -------------
# Configuration keys whose value git runs as a command, or as the program of a named tool, from
# every key that the git-config(1) manual page of git 2.43.0 documents (it includes the keys of
# git-send-email, git-gui, git-instaweb, and git-help); matched on the lowercased key, `.+` is
# any subsection. `alias.*` runs a shell command when its value starts with `!`, and
# `git <value>` otherwise.
_COMMAND_KEYS = re.compile(
    r"(?:core\.(?:pager|editor|sshcommand|fsmonitor|askpass|gitproxy|alternaterefscommand)"
    r"|pager\..+|sequence\.editor|diff\.external|diff\..+\.(?:textconv|command)"
    r"|(?:diff|merge)tool\..+\.(?:cmd|path)|merge\..+\.driver"
    r"|filter\..+\.(?:clean|smudge|process)|interactive\.difffilter"
    r"|credential\.(?:.+\.)?helper|gpg\.(?:.+\.)?program|gpg\.ssh\.defaultkeycommand"
    r"|alias\..+|sendemail\.(?:.+\.)?(?:sendmailcmd|smtpserver|tocmd|cccmd|headercmd)"
    r"|imap\.tunnel|trailer\..+\.(?:command|cmd)|(?:browser|man)\..+\.(?:cmd|path)"
    r"|web\.browser|man\.viewer|instaweb\.(?:httpd|browser)|guitool\..+\.cmd"
    r"|remote\..+\.(?:uploadpack|receivepack)|submodule\..+\.update"
    r"|uploadpack\.packobjectshook|gc\.recentobjectshook|tar\..+\.command)\Z", re.DOTALL)
# Keys that name a directory of programs, a file of configuration, or a helper program
# (`remote.<name>.vcs` runs git-remote-<value>): the policy cannot read what they run, so
# setting one asks.
_UNREAD_KEYS = re.compile(r"(?:core\.hookspath|include\.path|includeif\..+\.path"
                          r"|remote\..+\.vcs)\Z", re.DOTALL)
# Keys that make git run what the line does not show, unless set to one of the given values:
# `protocol.allow` and `protocol.<name>.allow` can turn on the ext:: transport, which runs its
# URL as a command, and `help.autoCorrect` runs the git command a mistyped one resembles.
_GUARDED_KEYS = ((re.compile(r"protocol\.(?:.+\.)?allow\Z", re.DOTALL), {"never"}),
                 (re.compile(r"help\.autocorrect\Z"), {"0", "never"}))
# The transport whose URL git runs as a command (git-remote-ext(1)): an argument or a setting
# that holds it asks, because the policy does not parse its command syntax.
_EXT_URL = "ext::"
EXT_SETTING = "an ext:: URL"
# Variables whose value git, gh, ssh, or man run as a command.
_COMMAND_VARIABLES = {"PAGER", "GIT_PAGER", "MANPAGER", "GIT_EDITOR", "EDITOR", "VISUAL",
                      "GIT_SEQUENCE_EDITOR", "GIT_SSH", "GIT_SSH_COMMAND", "GIT_EXTERNAL_DIFF",
                      "GIT_ASKPASS", "SSH_ASKPASS", "GIT_PROXY_COMMAND", "GH_PAGER", "GH_EDITOR",
                      "GH_BROWSER", "BROWSER"}
# Variables that name a directory of programs, a file of configuration, or settings in git's
# own quoting (GIT_CONFIG_PARAMETERS carries `-c`): setting one asks, except to /dev/null.
_UNREAD_VARIABLES = {"GIT_EXEC_PATH", "GIT_TEMPLATE_DIR", "GIT_CONFIG_PARAMETERS",
                     "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG", "LESSOPEN",
                     "LESSCLOSE"}
_CONFIG_PAIR = re.compile(r"GIT_CONFIG_(KEY|VALUE)_(\d+)\Z")
# Any listed variable named in a command line: with a substitution on the line, the marked
# parse runs (#206).
_LISTED_NAME = re.compile("|".join(sorted(
    _COMMAND_VARIABLES | _UNREAD_VARIABLES | {"GIT_ALLOW_PROTOCOL", "GIT_CONFIG_"})))
# Set to anything but `never`, it lists the protocols git may use, ext:: among them.
_PROTOCOL_VARIABLE = "GIT_ALLOW_PROTOCOL"
# Builtins whose arguments are assignments (`export PAGER=x`).
_DECLARATIONS = {"export", "declare", "typeset", "readonly", "local"}
# Builtins and keywords that assign a variable without a literal `NAME=value` (and the
# declarations above, which name a variable without a value or as a reference with `-n`).
_ASSIGNING = {"read", "mapfile", "readarray", "getopts", "let", "wait", "for", "select"}
CONFIG_COMMAND_REASON = (
    "The policy cannot read the command that {} makes git or another program run (a value "
    "expanded at run time, empty, read from the environment or from input, or a directory or "
    "file of programs or configuration, or a transport or setting that runs commands); write "
    "the value out (template ADR 0013).")
# The push refspecs of a remote (#410): git maps a push that names no destination, or a source
# only, through them, so a later push the policy reads as `feat/x` can update main. Setting
# one asks, by every form that sets a key (_config_setting); its value is also judged as a
# refspec of `git push`, so one naming a bot's branch is denied.
_PUSH_REFSPEC_KEY = re.compile(r"remote\..+\.push\Z", re.DOTALL)
PUSH_SETTING_REASON = (
    "Setting a push refspec (remote.<name>.push) changes where later pushes to that remote go, "
    "which the push rules cannot see on their command line; name the destination on each git "
    "push instead (AGENTS.md: Human-in-the-Loop Gates).")
# A branch's upstream (#440): with push.default=upstream, git pushes a branch named without a
# destination (`git push origin feat/x`) to its upstream. Setting one (`branch.<name>.merge`,
# `git branch -u`/`--set-upstream-to`, `--track`) is judged as a push to it
# (_config_setting, _git_upstream_writes): one naming dev or main asks, one naming a bot's
# branch is denied. One the policy cannot read, and push.default set to upstream (or its old
# name, tracking), ask.
_UPSTREAM_KEY = re.compile(r"branch\..+\.merge\Z", re.DOTALL)
_PUSH_DEFAULT_KEY = "push.default"
_UPSTREAM_MODES = {"upstream", "tracking"}
UPSTREAM_SETTING = "an upstream option"
UPSTREAM_SETTING_REASON = (
    "Setting a branch's upstream to a value the policy cannot read, or push.default to "
    "upstream, changes where a later push of that branch goes, which the push rules cannot "
    "see on its command line; write the upstream out, leave push.default as it is, and name "
    "the destination on each git push (AGENTS.md: Human-in-the-Loop Gates).")


_NAMEREF_FLAGS = re.compile(r"-[A-Za-z]*n[A-Za-z]*\Z")
# A word that hands bash an exported function (`BASH_FUNC_<name>%%=` since bash 4.3-p25,
# `BASH_FUNC_<name>()=` before): its body runs in place of the command <name> (#206).
_EXPORTED_FUNCTION = re.compile(r"BASH_FUNC_[^=]*=")
EXPORTED_FUNCTION = "an exported function"
# `declare +n R` and `${!R}` read or set a variable through another name, which the policy does
# not track; on a line that runs one of these programs, which read the listed variables, they
# ask (#206).
_UNNAMED_REFERENCE = re.compile(r"\+[A-Za-z]*n[A-Za-z]*\Z")
_INDIRECTION = "${!"
INDIRECT_REFERENCE = "${!NAME} or declare +n"
_VARIABLE_CONSUMERS = {"git", "gh", "ssh", "scp", "sftp", "man", "less",
                       "systemctl", "journalctl", "crontab", "xdg-open"}
# `${NAME:=value}` and `${NAME=value}` assign when NAME is unset (or empty).
_EXPANSION_ASSIGNMENT = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::?=)")
# A variable name that the shell expands (`declare "$R=x"`, `printf -v "$R"`, `eval "$R=x"`):
# it may name any listed variable, so it asks like the listed name would (#264).
_DYNAMIC_NAME = re.compile(r"[A-Za-z0-9_]*[$`]")
DYNAMIC_NAME = "a variable named by an expansion"
# The options of each assigning builtin that take a value (in the same word or the next, as
# bash's internal_getopt reads them), and those whose value names a variable to set.
_BUILTIN_OPTIONS = {"read": ("adinNptu", "a"), "mapfile": ("dnOsuCc", ""),
                    "readarray": ("dnOsuCc", ""), "wait": ("p", "p"), "printf": ("v", "v")}
MAPFILE_CALLBACK = "a mapfile callback"


def _eval_assignments(text, raw, mark):
    """The _Commands for the leading words of `text`, the script `eval` runs, that assign a
    variable named by an expansion (`eval "$R=x"` runs `GIT_PAGER=x`): each value judged as a
    command, and one that asks (#264)."""
    found = []
    for word in _shell_words(text):
        if _assignment_word(word):
            continue
        if "=" not in word or not _DYNAMIC_NAME.match(word):
            break
        lines = []
        _judged(word.partition("=")[2], DYNAMIC_NAME, lines)
        found += [c for line in lines for c in _commands(line, mark)]
        found.append(_Command(("eval",), "", raw=raw, unread=DYNAMIC_NAME))
    return found


def _quoted_operators(raw):
    """The words of the simple command `raw` that look like a redirection but are quoted, so
    are arguments (`declare '>' "$R=x"`); None when the policy cannot lex `raw`, so that no
    word is taken for a redirection."""
    words = _lex(raw)
    if words is None:
        return None
    return {text for text, _, shape, _ in words
            if _LEADING_REDIRECTION.match(text) and not _LEADING_REDIRECTION.match(shape)}


def _builtin_arguments(builtin, tokens, quoted=frozenset()):
    """(options, operands) of the builtin `tokens`, as bash passes them to it: redirections and
    their targets taken out (unless `quoted` lists the word, or is None), short options read
    in groups (`-np var`, `-pvar`) up to `--` or the first operand. `options` is a list of
    (letter, value), with value None for a flag."""
    words, i = [], 1
    while i < len(tokens):
        match = None if quoted is None or tokens[i] in quoted else (
            _LEADING_REDIRECTION.match(tokens[i]))
        if match:
            i += 2 if match.end() == len(tokens[i]) else 1
            continue
        words.append(tokens[i])
        i += 1
    takes = _BUILTIN_OPTIONS.get(builtin, ("", ""))[0]
    signs = ("-", "+") if builtin in _DECLARATIONS else ("-",)
    options, i = [], 0
    while i < len(words) and words[i].startswith(signs) and len(words[i]) > 1:
        word, i = words[i], i + 1
        if word == "--":
            break
        for k, letter in enumerate(word[1:], start=2):
            if letter in takes:
                value = word[k:] if k < len(word) else (words[i] if i < len(words) else "")
                i += 0 if k < len(word) else 1
                options.append((letter, value))
                break
            options.append((letter, None))
    return options, words[i:]


def _dynamic_names(builtin, tokens, quoted=frozenset()):
    """The words of the assigning builtin `tokens` that name a variable through an expansion
    (see _DYNAMIC_NAME), or []."""
    options, operands = _builtin_arguments(builtin, tokens, quoted)
    names = _BUILTIN_OPTIONS.get(builtin, ("", ""))[1]
    words = [value for letter, value in options if letter in names]
    if builtin == "printf":
        # Also any word that starts with -v, wherever it stands: stricter than bash.
        words += [w[2:] or (tokens[i + 2] if i + 2 < len(tokens) else "")
                  for i, w in enumerate(tokens[1:]) if w.startswith("-v")]
    elif builtin == "getopts":
        words += operands[1:2]
    elif builtin in ("for", "select"):
        words = []  # bash refuses an expanded name there
    elif builtin != "wait":
        words += operands
    return [w for w in words if _DYNAMIC_NAME.match(w)]


def _listed_variable(name):
    """True when the policy judges the value of the variable `name` (#199)."""
    return (name in _COMMAND_VARIABLES or name in _UNREAD_VARIABLES
            or name == _PROTOCOL_VARIABLE or name == "GIT_CONFIG_COUNT"
            or _CONFIG_PAIR.match(name) is not None)


def _unread_assignment(tokens, quoted=frozenset()):
    """The listed variable that a builtin sets without a literal `NAME=value` the policy can
    read (`read GIT_PAGER`, `printf -v GIT_PAGER`, `for GIT_PAGER in`, `export GIT_PAGER`,
    `declare -n R=X`), or "". Whatever the rest of the line runs, it asks."""
    builtin = Path(tokens[0]).name if tokens else ""
    if (builtin in _ASSIGNING or builtin in _DECLARATIONS or builtin == "printf") and (
            _dynamic_names(builtin, tokens, quoted)):
        return DYNAMIC_NAME
    if builtin in ("for", "select"):
        words = tokens[1:2]
    elif builtin == "printf":
        words = [w[2:] or (tokens[i + 2] if i + 2 < len(tokens) else "")
                 for i, w in enumerate(tokens[1:]) if w.startswith("-v")]
    elif builtin in _ASSIGNING or builtin in _DECLARATIONS:
        words = tokens[1:]
    else:
        return ""
    if builtin in _DECLARATIONS and any(_NAMEREF_FLAGS.match(w) for w in tokens[1:]):
        # A nameref makes a later `R=value` set whatever it points at: ask, whatever it names.
        return next((m.group() for m in map(_NAME.match, tokens[1:]) if m), builtin)
    if builtin in _DECLARATIONS:
        # `export -f NAME`, `declare -fx NAME`: a child shell runs the function for NAME.
        letters = "".join(w[1:] for w in tokens[1:] if w.startswith("-") and w != "--")
        if "f" in letters and (builtin == "export" or "x" in letters):
            return EXPORTED_FUNCTION
    for word in words:
        match = _NAME.match(word)
        if not match or not _listed_variable(match.group()):
            continue
        rest = word[match.end():]
        if rest and rest[0] not in "=+[":
            continue
        if builtin in _DECLARATIONS and rest.startswith("="):
            continue  # a literal assignment, judged by _configured_commands
        return match.group()
    return ""


def _setting_parts(prefix, tokens, raw, mark):
    """The parts (see _expanded) of the _Commands that the assignments and git configuration
    options of one simple command make a program run, and of one that carries the setting the
    policy cannot read (#199). A git subcommand's command (`git bisect run`) stays pending, so
    a chain of them takes no recursion as deep as the chain (#372)."""
    # Only a builtin that reads its own arguments needs its quoted redirection words: lexing
    # `raw` again for every simple command costs a long line its time budget (#156).
    builtin = Path(tokens[0]).name if tokens else ""
    reads_arguments = builtin in _ASSIGNING or builtin in _DECLARATIONS or builtin == "printf"
    quoted = _quoted_operators(str(raw)) if reads_arguments else frozenset()
    lines, unread = _configured_commands(prefix, tokens, quoted)
    found = [_line_part(line, mark) for line in lines]
    for match in _matches(_EXPANSION_ASSIGNMENT, raw):
        if _listed_variable(match.group(1)):
            unread = unread or match.group(1)
    if unread:
        found.append([_Command(tuple(prefix) or ("",), "", prefix=tuple(prefix), raw=raw,
                               unread=unread)])
    return found


def _configured_commands(prefix, tokens, quoted=frozenset()):
    """(lines, unread): the command lines that a simple command's assignments (before it, or
    as arguments of `export` and the like) and its git global options `-c`, `--config-env`,
    and `--exec-path=` set for a program to run, and the first such setting whose command the
    policy cannot read, or ""."""
    lines, unread, keys, values = [], "", {}, {}
    words = list(prefix)
    if tokens and Path(tokens[0]).name in _DECLARATIONS:
        words += tokens[1:]
    for word in words:
        end = _assignment_end(word)
        if end is None:
            continue
        name = _NAME.match(word).group()
        # `NAME+=` and `NAME[i]=` add to a value the policy does not know.
        value = word[end + 1:] if word[len(name)] == "=" else None
        pair = _CONFIG_PAIR.match(name)
        if pair:
            (keys if pair.group(1) == "KEY" else values)[pair.group(2)] = value
        elif name in _COMMAND_VARIABLES:
            unread = _judged(value, name, lines) or unread
        elif name in _UNREAD_VARIABLES and value != "/dev/null":
            unread = unread or name
        elif name == _PROTOCOL_VARIABLE and value != "never":
            unread = unread or name
    unread = unread or _unread_assignment(tokens, quoted)
    builtin = Path(tokens[0]).name if tokens else ""
    if builtin in _DECLARATIONS:
        for word in _dynamic_names(builtin, tokens, quoted):
            if "=" in word:
                # The value may be that of any listed variable: judge it as a command (#264).
                _judged(word.partition("=")[2], DYNAMIC_NAME, lines)
    if builtin in ("mapfile", "readarray"):
        # `mapfile -C text` runs `text` as a command line, as `eval` would (#264).
        for letter, value in _builtin_arguments(builtin, tokens, quoted)[0]:
            if letter == "C":
                unread = _judged(value, MAPFILE_CALLBACK, lines) or unread
    if tokens and Path(tokens[0]).name == "alias":
        unread = _shell_alias_values(tokens, lines) or unread
    for n, key in keys.items():
        if key is None or _unreadable_text(key) or _UNREAD_KEYS.match(key.lower()):
            unread = unread or f"GIT_CONFIG_KEY_{n}"
    for n, value in values.items():
        key = keys.get(n, "")
        if value is not None and _EXT_URL in value.lower():
            unread = unread or EXT_SETTING
        elif key == "":  # the key is set elsewhere, or not at all: the value may be any command
            unread = _judged(value, f"GIT_CONFIG_VALUE_{n}", lines) or unread
        elif key is not None and not _unreadable_text(key):
            unread = _config_setting(key, value, lines) or unread
    for word in words:
        if _EXPORTED_FUNCTION.search(word):
            unread = unread or EXPORTED_FUNCTION  # `env 'BASH_FUNC_git%%=() { ...; }'`
    if tokens and Path(tokens[0]).name == "git":
        unread = _git_config_options(tokens, lines) or unread
        unread = _git_config_writes(tokens, lines) or unread
        unread = _git_upstream_writes(tokens, lines) or unread
        unread = _git_run_commands(tokens, lines) or unread
        aliases = _line_aliases(tokens, keys, values)
        if aliases:
            unread = _git_alias_commands(tokens, aliases, lines) or unread
        if _any_word(tokens[1:], _ext_url_word):
            unread = unread or EXT_SETTING  # a URL, a `-c` value, or a key (`url.ext::...`)
    return lines, unread


def _git_config_options(tokens, lines):
    """Judge the settings of git's global options (see _configured_commands); return the
    first one whose command the policy cannot read, or ""."""
    unread, i = "", 1
    while i < len(tokens) and tokens[i].startswith("-") and tokens[i] != "-":
        word = tokens[i]
        option, eq, setting = word.partition("=")
        if word in ("-c", "--config-env"):
            option, eq, setting = word, "=", tokens[i + 1] if i + 1 < len(tokens) else ""
        i += 2 if word in _GLOBAL_VALUE_OPTIONS["git"] else 1
        if option == "--exec-path" and eq:
            unread = unread or "git --exec-path"  # a directory of git commands
        if option not in ("-c", "--config-env") or not eq:
            continue
        key, has_value, value = setting.partition("=")
        if not key or _unreadable_text(key):
            unread = unread or f"git {option}"  # `-c "$KV"` may set any key
        elif has_value or option == "--config-env" or _guarded(key) is not None:
            # `--config-env=<key>=<variable>` reads the value from the environment; `-c <key>`
            # without `=` sets a guarded key to a value it does not list.
            unread = _config_setting(key, value if option == "-c" else None, lines) or unread
    return unread


# `git config` actions and subcommands that write no value (#206); every other form may write.
_CONFIG_NO_WRITE = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color",
                    "--get-colorbool", "--list", "-l", "--unset", "--unset-all",
                    "--remove-section", "--edit", "-e"}
_CONFIG_NO_WRITE_SUBCOMMANDS = {"get", "list", "unset", "remove-section", "edit"}
CONFIG_RENAME = "git config --rename-section"


# The options of git-config(1): those that take a value, and the flags (the mode words among
# them, `_CONFIG_NO_WRITE`). A word that is neither, or an abbreviation that is not unique
# among them, is an option the policy does not know (#206).
_CONFIG_VALUE_OPTIONS = {"--file", "--blob", "--type", "--default", "--comment", "--value",
                         "--url"}
_CONFIG_FLAG_OPTIONS = _CONFIG_NO_WRITE | {
    "--replace-all", "--add", "--global", "--system", "--local", "--worktree",
    "--rename-section", "--fixed-value", "--no-fixed-value", "--bool", "--int",
    "--bool-or-int", "--bool-or-str", "--path", "--expiry-date", "--null", "-z",
    "--name-only", "--includes", "--no-includes", "--show-origin", "--show-scope", "--all",
    "--regexp", "--show-names", "--no-type"}
_CONFIG_SHORT_MODES = {"l": "--list", "e": "--edit"}


def _config_scan(args):
    """(modes, positional) of the `git config` arguments `args`: the mode words (`--get`,
    `--list`, ...) that git reads as options, and the words left as positionals, with each
    option's value skipped. None when an option is unknown or ambiguous."""
    known = _CONFIG_VALUE_OPTIONS | _CONFIG_FLAG_OPTIONS
    modes, positional, i = [], [], 0
    while i < len(args):
        word = args[i]
        i += 1
        if word == "--":
            positional += args[i:]
            break
        if word.startswith("--"):
            name, eq, _ = word.partition("=")
            found = [name] if name in known else [
                o for o in known if len(name) >= 4 and o.startswith(name)]
            if len(found) != 1:
                return None
            if found[0] in _CONFIG_VALUE_OPTIONS:
                i += 0 if eq else 1  # `--comment x` takes the next word; `--comment=x` does not
            elif eq:
                return None
            elif found[0] in _CONFIG_NO_WRITE or found[0] == "--rename-section":
                modes.append(found[0])
        elif word.startswith("-") and len(word) > 1:
            for k, letter in enumerate(word[1:], start=1):
                if letter == "f":
                    i += 0 if word[k + 1:] else 1
                    break
                if letter in _CONFIG_SHORT_MODES:
                    modes.append(_CONFIG_SHORT_MODES[letter])
                elif letter != "z":
                    return None
        else:
            positional.append(word)
    return modes, positional


def _config_write_pairs(args):
    """The (word, next word) pairs of a `git config` command (its arguments `args`, after the
    subcommand) that may set a key to a value, or [] when it only reads, unsets, or removes.

    It reads as a read only a command with exactly one mode word (`--get`, `--list`, `get`,
    ...) that git reads as a mode: the value of an option that takes one (`--comment --get`) is
    skipped. Two mode words, or an option the policy does not know, are judged as a write. A
    write reads every word as a possible key and the word after it as its value: a misread can
    only make the decision stricter.
    """
    scan = _config_scan(args)
    if scan is not None:
        modes, positional = scan
        subcommand = bool(positional[:1]) and positional[0] in _CONFIG_NO_WRITE_SUBCOMMANDS
        if len(modes) + subcommand == 1 and all(m in _CONFIG_NO_WRITE for m in modes):
            return []
    return list(zip(args, args[1:]))


def _git_config_writes(tokens, lines):
    """Judge the values that the `git config` command `tokens` writes to command-valued keys
    (see _config_setting), whatever the scope or file; return the first setting the policy
    cannot read, or "" (#206). The file it writes is read by every later git command."""
    stripped = _strip_globals(_git_words(tokens))[0]
    if stripped[1:2] == ["clone"]:
        return _clone_config(stripped[2:], lines)
    if stripped[1:2] != ["config"]:
        return ""
    args, unread = stripped[2:], ""
    positional = [w for w in args if not w.startswith("-")]
    if positional[:1] == ["rename-section"] or any(
            len(w) >= 5 and "--rename-section".startswith(w.partition("=")[0]) for w in args):
        return CONFIG_RENAME  # it can turn any key already in the file into a command key
    for key, value in _config_write_pairs(args):
        if key.startswith("-"):
            continue
        if _unreadable_text(key):
            unread = unread or "git config"  # `git config "$KEY" x` may set any key
        else:
            unread = _config_setting(key, value, lines) or unread
    return unread


def _clone_config(args, lines):
    """Judge the settings that `git clone -c <key>=<value>` (`--config`, abbreviated, or
    attached) writes into the new repository's configuration; return the first one the policy
    cannot read, or "" (#206)."""
    unread = ""
    for i, word in enumerate(args):
        following = args[i + 1] if i + 1 < len(args) else ""
        setting = None
        if word.startswith("--"):
            option, eq, value = word.partition("=")
            if len(option) >= 5 and "--config".startswith(option):
                setting = value if eq else following
        elif word.startswith("-"):
            for k, letter in enumerate(word[1:], start=2):
                if letter == "c":
                    setting = word[k:] or following
                if letter in "cobju":
                    break
        if setting is None:
            continue
        key, _, value = setting.partition("=")
        if not key or _unreadable_text(key):
            unread = unread or "git clone --config"
        else:
            unread = _config_setting(key, value, lines) or unread
    return unread


def _written_aliases(commands):
    """{name: [value, ...]}: the git aliases that a `git config` command among `commands`
    writes (see _line_aliases)."""
    aliases = {}
    for c in commands:
        if not c.words or c.words[0] != "git":
            continue
        stripped = _strip_globals(_git_words(c.words))[0]
        if stripped[1:2] != ["config"]:
            continue
        for key, value in _config_write_pairs(stripped[2:]):
            if key.lower().startswith("alias.") and len(key) > 6:
                aliases.setdefault(key[6:].lower(), []).append(value)
    return aliases


SHELL_ALIAS = "a shell alias"
# The reserved words that open a compound command, and the word that closes each.
_COMPOUND_CLOSERS = {"if": "fi", "case": "esac", "do": "done", "{": "}", "[[": "]]"}
# The reserved words after which the next word is again in command position.
_COMMAND_POSITION_WORDS = {"if", "then", "elif", "else", "do", "while", "until", "!", "{",
                           "time"}
# Separators after which the next word is in command position, and the parentheses.
_ALIAS_SEPARATOR = re.compile(r"([;&|()\n])")


def _complete_line(text):
    """True when `text`, an alias value, is a complete command line on its own: no open quote,
    trailing backslash, comment, here-document, parenthesis, or compound command (#264). bash
    puts an alias value into its input before it parses it, so a value that is not complete
    takes in the words that follow it (`alias p='echo "'`), which the policy cannot follow."""
    words, followed = _lex(text), _lex(text + " :")
    if words is None or followed is None or len(followed) != len(words) + 1:
        return False  # an open quote or backslash, or a comment that takes in what follows
    shape = " ".join(w[2] for w in words)
    if re.search(r"(?<!<)<<(?!<)", shape) or shape.count("(") != shape.count(")"):
        return False
    depth, position = {}, True
    for piece in _ALIAS_SEPARATOR.split(shape):
        for word in piece.split() if not _ALIAS_SEPARATOR.fullmatch(piece) else []:
            if position or word == "]]":
                for opener, closer in _COMPOUND_CLOSERS.items():
                    if word == opener:
                        depth[opener] = depth.get(opener, 0) + 1
                    elif word == closer:
                        depth[opener] = depth.get(opener, 0) - 1
            position = word in _COMMAND_POSITION_WORDS
        if _ALIAS_SEPARATOR.fullmatch(piece):
            position = True
    return not any(depth.values())


def _shell_aliases(commands):
    """{name: [value, ...]}: the shell aliases that an `alias` command among `commands` sets
    (#264). Every value is kept, so a name set twice is judged both ways."""
    aliases = {}
    for c in commands:
        if c.words and c.words[0] == "alias":
            for word in c.words[1:]:
                name, eq, value = word.partition("=")
                if eq and name and not word.startswith("-"):
                    aliases.setdefault(name, []).append(value)
    return aliases


def _shell_alias_values(tokens, lines):
    """Add the value of each alias that the `alias` command `tokens` sets to `lines`, as a
    command line; return SHELL_ALIAS when the policy cannot read one, or "" (#264). The value
    is judged whether or not the line uses the alias, as a `git config alias.*` value is."""
    unread = ""
    for value in _shell_aliases([_Command(tuple(tokens), "")]).values():
        for text in value:
            unread = _judged(text, SHELL_ALIAS, lines) or unread
            if not _complete_line(text):
                unread = unread or SHELL_ALIAS
    return unread


def _shell_alias_commands(commands, mark):
    """The commands that the shell aliases set on the line (see _shell_aliases) run where a
    command on the line names one, expanded as bash expands them: the value replaces the
    command word, and a name already expanded in the chain is not expanded again (#264).
    bash expands an alias only on a later line, after `shopt -s expand_aliases`; judging every
    use can only make the decision stricter."""
    aliases = _shell_aliases(commands)
    if not aliases:
        return []
    found, unread, budget = [], "", _ALIAS_EXPANSIONS
    pending = [(c.words, frozenset(), c.raw) for c in commands]
    while pending:
        words, seen, raw = pending.pop()
        if not words or words[0] not in aliases or words[0] in seen:
            continue
        if len(seen) >= _ALIAS_DEPTH or budget <= 0:
            unread = unread or SHELL_ALIAS
            continue
        for value in aliases[words[0]]:
            budget -= 1
            if not value.strip() or _unreadable_text(value) or not _complete_line(value):
                unread = unread or SHELL_ALIAS
                continue
            expanded = _commands(value + (" " + shlex.join(words[1:]) if words[1:] else ""),
                                 mark)
            found.extend(expanded)
            pending.extend((c.words, seen | {words[0]}, c.raw) for c in expanded)
    if unread:
        found.append(_Command(("alias",), "", raw="alias", unread=unread))
    return found


def _line_commands(command, mark=False):
    """`_commands(command, mark)`, the commands that the git aliases a `git config` command
    on the line writes run where a later git command on the line uses them (#206), and the
    commands that the shell aliases set on the line run (#264)."""
    commands = _commands(command, mark)
    commands = commands + _shell_alias_commands(commands, mark)
    aliases = _written_aliases(commands)
    if not aliases:
        return commands
    found = []
    for c in commands:
        if not c.words or c.words[0] != "git":
            continue
        lines = []
        unread = _git_alias_commands(list(c.words), aliases, lines)
        found.extend(cmd for line in lines for cmd in _commands(line, mark))
        if unread:
            found.append(_Command(c.words, "", raw=c.raw, unread=unread))
    return commands + found


# Subcommands that run a command given as an argument (#205): `git submodule foreach <cmd...>`
# runs it with shell semantics, `git bisect run <cmd> [args]` runs an argv, and the options
# of _GIT_OPTION_COMMANDS run their value with shell semantics.
_GIT_RUNS = {"submodule", "bisect"}
# Options whose value git runs as a shell command (#205, #206), per subcommand: (the long
# options, each with the length of its shortest abbreviation git accepts; the short options
# that take the command; the other short options that take a value, so a letter after one in
# the same word is part of that value). `git rebase -x`/`--exec`; `git difftool -x`/`--extcmd`;
# the filters of `git filter-branch` (a shell script: no abbreviations); `git send-email`'s
# commands; and the program that the transport commands run on the other side, which git runs
# with a shell for a local or ssh remote. `-u` is `--upload-pack` for clone (and is read so for
# ls-remote), but `--update-head-ok` for fetch.
_UPLOAD_PACK = ("--upload-pack", 5)
_RECEIVE_PACK = ("--receive-pack", 6)
_EXEC = ("--exec", 5)
_GIT_OPTION_COMMANDS = {
    "rebase": (dict([("--exec", 4)]), "x", "sXC"),
    "difftool": (dict([("--extcmd", 5)]), "x", "t"),
    "filter-branch": ({name: len(name) for name in (
        "--env-filter", "--tree-filter", "--index-filter", "--msg-filter", "--commit-filter",
        "--parent-filter", "--tag-name-filter", "--setup")}, "", ""),
    "send-email": (dict([("--to-cmd", 7), ("--cc-cmd", 7), ("--header-cmd", 5),
                         ("--sendmail-cmd", 7), ("--smtp-server", 8)]), "", ""),
    "fetch": (dict([_UPLOAD_PACK]), "", ""),
    "pull": (dict([_UPLOAD_PACK]), "", ""),
    "clone": (dict([_UPLOAD_PACK]), "u", "obcj"),
    "ls-remote": (dict([_UPLOAD_PACK, _EXEC]), "u", ""),
    "fetch-pack": (dict([_UPLOAD_PACK, _EXEC]), "", ""),
    "push": (dict([_RECEIVE_PACK, _EXEC]), "", "o"),
    "send-pack": (dict([_RECEIVE_PACK, _EXEC]), "", ""),
    "archive": (dict([_EXEC]), "", "o"),
}
_GIT_RUNS |= set(_GIT_OPTION_COMMANDS)
# How many aliases on the line one expansion may follow (`a` runs `b`, which runs `c`), and how
# many expansions one command may have in all: past either, the command asks.
_ALIAS_DEPTH = 5
_ALIAS_EXPANSIONS = 50
ALIAS_SETTING = "a git alias"


def _git_words(words):
    """`["git"] + words[1:]`: a view for a _Words view, not a copy (#375)."""
    return ["git"] + (words[1:] if isinstance(words, _Words) else list(words[1:]))


def _git_runs(words):
    """The subcommand of the git command `words` (global options kept) when it is one that can
    run a command given as an argument (_GIT_RUNS), or None."""
    if not words or Path(words[0]).name != "git":
        return None
    stripped = _strip_globals(_git_words(words))[0]
    return stripped[1] if len(stripped) > 1 and stripped[1] in _GIT_RUNS else None


def _git_run_commands(tokens, lines):
    """Add the command lines that `git submodule foreach`, `git bisect run`, and the options of
    _GIT_OPTION_COMMANDS run to `lines`; return the form whose command the policy cannot read,
    or "" (#205, #206).

    Every word is read as a possible option of _GIT_OPTION_COMMANDS, since the policy does not
    track which option takes the next word: a word read as a command that git reads as a value
    can only make the decision stricter.
    """
    sub = _git_runs(tokens)
    if sub is None:
        return ""
    args = _strip_globals(_git_words(tokens))[0][2:]
    unread = ""
    if sub in _GIT_OPTION_COMMANDS:
        longs, letters, value_letters = _GIT_OPTION_COMMANDS[sub]
        for i, word in enumerate(args):
            following = args[i + 1] if i + 1 < len(args) else None
            if word.startswith("--"):
                option, eq, value = word.partition("=")
                for name, shortest in longs.items():
                    if len(option) >= shortest and name.startswith(option):
                        unread = _run_line(value if eq else following, f"git {sub} {name}",
                                           lines) or unread
            elif word.startswith("-"):
                for k, letter in enumerate(word[1:], start=2):
                    if letter in letters:
                        value = word[k:] or following
                        unread = _run_line(value, f"git {sub} -{letter}", lines) or unread
                    if letter in letters or letter in value_letters:
                        break
        return unread
    if sub == "submodule":
        rest = _skip_options(args, ())
        if rest[:1] != ["foreach"]:
            return ""
        command = _skip_options(rest[1:], ())
        name, shell = "git submodule foreach", True
    else:
        if args[:1] != ["run"]:
            return ""
        command, name, shell = args[1:], "git bisect run", False
    if not command:
        return ""  # git refuses to run without a command
    if command[0] == "" or _any_word(command, _unreadable_word):
        return name
    if shell:
        # Run with a shell as `<first word> "$@"`, or by older git as `eval "$@"`: judge both.
        lines.append(" ".join(command))
        if len(command) > 1:
            lines.append(command[0] + " " + shlex.join(command[1:]))
    elif isinstance(command, _Words):
        # With no expansion in its words, shlex.join(command) is _requoted's text of them,
        # which reads back as the same words: hand them on, not the text (#375).
        lines.append(command)
    else:
        lines.append(shlex.join(command))
    return ""


def _run_line(value, name, lines):
    """Add `value`, a command line run with shell semantics, to `lines`; return `name` when
    the policy cannot read it (missing, empty, or expanded at run time), or ""."""
    if value is None:
        return ""  # git refuses an option without its value
    if not value.strip() or _unreadable_text(value):
        return name
    lines.append(value)
    return ""


def _line_aliases(tokens, keys, values):
    """{name: [value, ...]}: the git aliases that the git command `tokens` sets on the line,
    with `-c alias.<name>=<value>` and `--config-env` among its global options or the
    `GIT_CONFIG_KEY_<n>`/`GIT_CONFIG_VALUE_<n>` assignments before it (`keys`, `values`).
    Names are lowercased, as git compares them; a value is None when the line does not hold it.
    Every value is kept, so a name set twice is judged both ways."""
    aliases = {}

    def add(key, value):
        if key is not None and key.lower().startswith("alias.") and len(key) > 6:
            aliases.setdefault(key[6:].lower(), []).append(value)

    for n, key in keys.items():
        add(key, values.get(n))
    i = 1
    while i < len(tokens) and tokens[i].startswith("-") and tokens[i] != "-":
        word = tokens[i]
        option, eq, setting = word.partition("=")
        if word in ("-c", "--config-env"):
            option, eq, setting = word, "=", tokens[i + 1] if i + 1 < len(tokens) else ""
        i += 2 if word in _GLOBAL_VALUE_OPTIONS["git"] else 1
        if option in ("-c", "--config-env") and eq:
            key, has_value, value = setting.partition("=")
            add(key, value if option == "-c" and has_value else None)
    return aliases


def _git_alias_commands(tokens, aliases, lines):
    """Add the commands that the git command `tokens` runs when its subcommand word names an
    alias set on the line (`aliases`, see _line_aliases) to `lines`, expanded as git expands
    them: a value without `!` runs `git <global options before it> <value> <arguments>`, which
    may name another alias, and a `!` value runs `<value> <arguments>` with a shell. Return the
    alias whose command the policy cannot read, or "". git runs a built-in command rather than
    an alias of the same name; judging the alias too can only make the decision stricter."""
    unread, budget = "", _ALIAS_EXPANSIONS
    pending = [(["git"] + list(tokens[1:]), 0)]
    while pending:
        words, depth = pending.pop()
        stripped = _strip_globals(words)[0]
        if len(stripped) < 2 or stripped[1].lower() not in aliases:
            if depth:
                lines.append(shlex.join(words))
            continue
        name = stripped[1].lower()
        if depth >= _ALIAS_DEPTH or budget <= 0:
            unread = unread or ALIAS_SETTING
            continue
        position = len(words) - len(stripped) + 1
        before, after = words[:position], words[position + 1:]
        for value in aliases[name]:
            budget -= 1
            if value is None or _unreadable_text(value) or not value.strip(" \t\n!"):
                unread = unread or f"alias.{name}"
            elif value.startswith("!"):
                lines.append(value[1:] + (" " + shlex.join(after) if after else ""))
            else:
                try:
                    expanded = shlex.split(value)
                except ValueError:
                    unread = unread or f"alias.{name}"
                    continue
                pending.append((before + expanded + after, depth + 1))
    return unread


def _config_setting(key, value, lines):
    """Add the command that the configuration `key = value` runs to `lines`; return the key
    when the policy cannot read it, or "". `value` is None when it is not on the line."""
    lowered = key.lower()
    if _EXT_URL in lowered or (value is not None and _EXT_URL in value.lower()):
        return EXT_SETTING
    if _PUSH_REFSPEC_KEY.match(lowered):
        if value is not None and not _unreadable_text(value):
            lines.append("git push remote " + shlex.quote(value))
        return key
    if _UPSTREAM_KEY.match(lowered):
        return key if _upstream_line(value, lines) else ""
    if lowered == _PUSH_DEFAULT_KEY:
        unread = value is None or _unreadable_text(value) or value.lower() in _UPSTREAM_MODES
        return key if unread else ""
    if _UNREAD_KEYS.match(lowered):
        return key
    safe = _guarded(key)
    if safe is not None:
        return key if value is None or value.lower() not in safe else ""
    if not _COMMAND_KEYS.match(lowered):
        return ""
    git = lowered.startswith("alias.") and value is not None and not value.startswith("!")
    return _judged(value, key, lines, git)


def _upstream_line(value, lines):
    """Add a `git push` of each ref the upstream `value` can name on its remote to `lines`, so
    the push rules judge it (#440); return True when the policy cannot read it. `origin/main`
    and `refs/remotes/origin/main` name main; the policy does not know which remotes exist, so
    the value itself is judged too (a local upstream such as `main`)."""
    if value is None or _unreadable_text(value):
        return True
    if value.startswith("refs/remotes/"):
        value = value[len("refs/remotes/"):]
    refs = [value] + ([value.partition("/")[2]] if "/" in value else [])
    lines.extend("git push remote " + shlex.quote(ref) for ref in refs)
    return False


# The git commands that set a branch's upstream (#440), with, per command, the short options
# whose value is a branch name to create (so the rest of their word is not read as letters).
_UPSTREAM_COMMANDS = {"branch": "", "checkout": "bB", "switch": "cC"}
# Per command, the long options whose value a separate word can hold (#462), so that word is
# not read as short flags: the `t` in `git branch --sort -committerdate` is not `--track`. A
# word that may abbreviate one skips the next word too; git refuses an ambiguous abbreviation.
_UPSTREAM_VALUE_OPTIONS = {
    "branch": ("--sort", "--format", "--contains", "--no-contains", "--merged", "--no-merged",
               "--points-at"),
    "checkout": ("--orphan", "--conflict", "--pathspec-from-file"),
    "switch": ("--orphan", "--conflict"),
}


def _git_upstream_writes(tokens, lines):
    """Judge the upstream that the git command `tokens` sets (see _upstream_line): the value of
    `git branch -u`/`--set-upstream-to`, abbreviated or attached, and with `--track`/`-t` on
    `git branch`, `git checkout`, or `git switch`, each word that is not an option (the start
    point among them: a misread can only make the decision stricter). Return UPSTREAM_SETTING
    when the policy cannot read one, or "". A start point without `--track` sets an upstream
    only when branch.autoSetupMerge does, which the policy does not see (template ADR 0045)."""
    stripped = _strip_globals(_git_words(tokens))[0]
    sub = stripped[1] if len(stripped) > 1 else None
    if sub not in _UPSTREAM_COMMANDS:
        return ""
    args, upstreams, words, track, i = stripped[2:], [], [], False, 0
    while i < len(args):
        word = args[i]
        i += 1
        if word == "--":
            words += args[i:] if sub == "branch" else []  # checkout and switch: paths follow
            break
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            if sub == "branch" and len(name) >= 6 and "--set-upstream-to".startswith(name):
                if not eq and i < len(args):
                    value, i = args[i], i + 1
                upstreams.append(value if eq or value else None)
            elif len(name) >= 4 and "--track".startswith(name):
                track = True
            elif not eq and len(name) > 2 and any(
                    option.startswith(name) for option in _UPSTREAM_VALUE_OPTIONS[sub]):
                i += 1  # the option's value, not an upstream or a group of flags
        elif word.startswith("-") and len(word) > 1:
            for k, letter in enumerate(word[1:], start=2):
                track = track or letter == "t"
                if sub == "branch" and letter == "u":
                    value = word[k:]
                    if not value and i < len(args):
                        value, i = args[i], i + 1
                    upstreams.append(value or None)
                    break
                if letter in _UPSTREAM_COMMANDS[sub]:
                    break
        else:
            words.append(word)
    unread = ""
    for value in upstreams + (words if track else []):
        if value is not None and _upstream_line(value, lines):
            unread = UPSTREAM_SETTING
    return unread


def _guarded(key):
    """The values that keep a _GUARDED_KEYS key safe, or None for any other key."""
    return next((safe for pattern, safe in _GUARDED_KEYS if pattern.match(key.lower())), None)


def _judged(value, name, lines, git=False):
    """Add `value`, a command line run with shell semantics (`git <value>` with `git`), to
    `lines`; return `name` when the policy cannot read it, or ""."""
    if value is None or _unreadable_text(value) or not value.strip(" \t\n!"):
        return name
    line = "git " + value if git else value[1:] if value.startswith("!") else value
    reading = getattr(_lexed, "reading", None)
    if reading is not None:
        reading.lenient.add(line)  # a value run later, not the end of this line (_Reading)
        reading.changed = True
    lines.append(line)
    return ""


def _unreadable_text(text):
    """True when the shell or git would expand `text` at run time (an expansion, or the mark a
    substitution leaves), so the policy cannot read it."""
    return "$" in text or "`" in text


# ---- gh commands (template ADR 0014, amendment) ---------------------------------------------
# Every built-in gh command (gh 2.99, `gh help reference`): each group's subcommands, or None
# for a command without any. A first word not listed is a user alias (`gh alias set`) or an
# extension: the policy cannot see what it runs, so it is denied (#152).
_GH_COMMANDS = {
    "agent-task": {"create", "list", "view"},
    "alias": {"delete", "import", "list", "set"},
    "api": None,
    "attestation": {"download", "trusted-root", "verify"},
    "auth": {"login", "logout", "refresh", "setup-git", "status", "switch", "token"},
    "browse": None,
    "cache": {"delete", "list"},
    "codespace": {"code", "cp", "create", "delete", "edit", "jupyter", "list", "logs", "ports",
                  "rebuild", "ssh", "stop", "view"},
    "completion": None,
    "config": {"clear-cache", "get", "list", "set"},
    "copilot": None,
    "discussion": {"comment", "create", "edit", "list", "view"},
    "extension": {"browse", "create", "exec", "install", "list", "remove", "search", "upgrade"},
    "gist": {"clone", "create", "delete", "edit", "list", "rename", "view"},
    "gpg-key": {"add", "delete", "list"},
    "help": None,
    "issue": {"close", "comment", "create", "delete", "develop", "edit", "list", "lock", "pin",
              "reopen", "status", "transfer", "unlock", "unpin", "view"},
    "label": {"clone", "create", "delete", "edit", "list"},
    "licenses": None,
    "org": {"list"},
    "pr": {"checkout", "checks", "close", "comment", "create", "diff", "edit", "list", "lock",
           "merge", "ready", "reopen", "revert", "review", "status", "unlock", "update-branch",
           "view"},
    "preview": {"prompter"},
    "project": {"close", "copy", "create", "delete", "edit", "field-create", "field-delete",
                "field-list", "item-add", "item-archive", "item-create", "item-delete",
                "item-edit", "item-list", "link", "list", "mark-template", "unlink", "view"},
    "release": {"create", "delete", "delete-asset", "download", "edit", "list", "upload",
                "verify", "verify-asset", "view"},
    "repo": {"archive", "autolink", "clone", "create", "delete", "deploy-key", "edit", "fork",
             "gitignore", "license", "list", "read-dir", "read-file", "rename", "set-default",
             "sync", "unarchive", "view"},
    "ruleset": {"check", "list", "view"},
    "run": {"cancel", "delete", "download", "list", "rerun", "view", "watch"},
    "search": {"code", "commits", "issues", "prs", "repos"},
    "secret": {"delete", "list", "set"},
    "skill": {"install", "list", "preview", "publish", "search", "update"},
    "ssh-key": {"add", "delete", "list"},
    "status": None,
    "variable": {"delete", "get", "list", "set"},
    "version": None,
    "workflow": {"disable", "enable", "list", "run", "view"},
}
# gh's own command aliases (the ALIASES section of each command's help).
_GH_ALIASES = {"agent": "agent-task", "agents": "agent-task", "agent-tasks": "agent-task",
               "at": "attestation", "cs": "codespace", "ext": "extension",
               "extensions": "extension", "rs": "ruleset", "skills": "skill"}
_GH_SUBCOMMAND_ALIASES = {
    **{(group, "ls"): "list" for group, subs in _GH_COMMANDS.items() if subs and "list" in subs},
    **{(group, "new"): "create" for group in ("gist", "issue", "pr", "release", "repo")},
    ("pr", "co"): "checkout", ("extension", "uninstall"): "remove",
    ("secret", "remove"): "delete", ("variable", "remove"): "delete",
    ("skill", "add"): "install", ("skill", "show"): "preview",
}
# Groups whose subcommands can post text: an unknown subcommand there is denied too.
_GH_POSTING_GROUPS = {"pr", "issue", "release", "gist", "discussion"}
# Commands that change what a gh command name runs: denied for agents, asked for the session.
_GH_COMMAND_CHANGES = {("alias", "set"), ("alias", "import"), ("alias", "delete"),
                       ("extension", "install"), ("extension", "upgrade"),
                       ("extension", "exec"), ("extension", "create"), ("extension", "browse")}
# Boolean flags of the root command and of a group, which take no value.
_GH_ROOT_FLAGS = {"-h", "--help", "--version"}
_GH_GROUP_FLAGS = {"-h", "--help"}


def _gh_find(args, flags):
    """The index of the first command word in `args`, found as cobra's stripFlags finds it:
    an option without `=` (a long one, or a single short letter) that is not a boolean flag of
    the command (`flags`) takes the next word as its value. None when there is none."""
    i = 0
    while i < len(args):
        word = args[i]
        if word == "--":
            return None
        if ("=" not in word and word not in flags
                and (word.startswith("--") or (word.startswith("-") and len(word) == 2))):
            if len(args) - i - 1 <= 1:
                return None
            i += 2
            continue
        if word and not word.startswith("-"):
            return i
        i += 1
    return None


def _gh_command(args):
    """(path, positions): the command words of `gh <args>` with gh's aliases resolved
    (`pr new` is `pr create`), and their indexes in `args`. The group's word is removed before
    its subcommand is looked for, as cobra does, so options may stand before either."""
    rest, path, positions = list(range(len(args))), [], []
    for flags in (_GH_ROOT_FLAGS, _GH_GROUP_FLAGS):
        found = _gh_find([args[k] for k in rest], flags)
        if found is None:
            break
        k = rest.pop(found)
        word = args[k]
        name = (_GH_SUBCOMMAND_ALIASES.get((path[0], word), word) if path
                else _GH_ALIASES.get(word, word))
        path.append(name)
        positions.append(k)
        if _GH_COMMANDS.get(name) is None:
            break
    return path, positions


def _gh_partial(path):
    """Whether the gh command `path` (from _gh_command) stops before a subcommand: no
    command word at all, or a group without its subcommand (`gh pr`) (#1083)."""
    return not path or (_GH_COMMANDS.get(path[0]) is not None and len(path) < 2)


def _gh_unknown(path):
    """Why the gh command `path` (from _gh_command) is not a built-in command, or None."""
    if path and path[0] not in _GH_COMMANDS:
        return f"gh {path[0]} is not a built-in gh command"
    if len(path) > 1 and path[0] in _GH_POSTING_GROUPS and path[1] not in _GH_COMMANDS[path[0]]:
        return f"gh {path[0]} {path[1]} is not a built-in gh command"
    return None


# ---- Review verdicts (template ADR 0014) ----------------------------------------------------
# Same patterns as scripts/agent_merge.py (a test keeps them identical).
REVIEW_VERDICT = re.compile(r"^REVIEW-VERDICT:\s*(\w+)", re.MULTILINE)
# Denied to agents, though it no longer counts, so old instructions cannot revive it (template ADR 0063).
MAINTAINER_VERDICT = re.compile(r"^MAINTAINER-VERDICT:\s*(\w+)", re.MULTILINE)
REVIEWED_HEAD = re.compile(r"^REVIEWED-HEAD:\s*([0-9a-f]{7,40})\b", re.MULTILINE)
# The record of reviewer verdicts, under the git common directory (shared by every worktree).
VERDICT_RECORD = "agents/verdicts.jsonl"
# The merge decisions scripts/agent_merge.py appends, next to it (a test keeps the names equal).
MERGE_DECISIONS = "agents/merge-decisions.jsonl"
# The launch record scripts/agent_launch.py appends for each launched role session, next to it;
# its format is documented in that script (template ADR 0063, decision 3).
LAUNCH_RECORD = "agents/launches.jsonl"
ROLE_VARIABLES = ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT")
# Grok Build's agent host runs as `cursor-agent` (tests/fixtures/grok/README.md), so starting it,
# or `agent`, starts an agent session as `grok` does (template ADR 0071).
_AGENT_HOST_START_REASON = ("Starting an agent session through the Grok Build agent host "
                            "(cursor-agent, agent) requires explicit user approval (AGENTS.md: "
                            "Human-in-the-Loop Gates; template ADRs 0063 and 0071).")
_AGENT_AGENT_HOST_START_REASON = ("Only the main session may start the Grok Build agent host "
                                  "(cursor-agent, agent); a launched role cannot start another "
                                  "(template ADRs 0063 and 0071).")
_AGY_START_REASON = ("Starting an Antigravity role session requires explicit user approval "
                     "(AGENTS.md: Human-in-the-Loop Gates; template ADR 0065).")
_AGENT_AGY_START_REASON = ("Only the main session may start agy; a launched role cannot start "
                           "another (template ADR 0065).")
_GROK_START_REASON = ("Starting a Grok Build agent session requires explicit user approval "
                      "(AGENTS.md: Human-in-the-Loop Gates; template ADRs 0059 and 0063).")
_AGENT_GROK_START_REASON = ("Only the main session may start grok as an agent; a launched role "
                            "cannot start another (template ADRs 0059 and 0063).")
# The grok commands that start no agent (`grok --help`): the version and help options alone,
# and the subcommands that print and exit. Every other grok command may start one: a prompt,
# `-p`/`--single`, `--prompt-file`, `--agent`, a bare `grok`, or `grok agent` (#1386).
_GROK_INFO_OPTIONS = frozenset({"--version", "-v", "--help", "-h"})
_GROK_INFO_COMMANDS = frozenset({"models", "inspect", "version", "help"})


def _grok_start(words):
    """True when the simple command `words` runs grok in a way that may start an agent."""
    if not words or os.path.basename(words[0]) != "grok":
        return False
    rest = list(words[1:])
    if len(rest) == 1 and rest[0] in _GROK_INFO_OPTIONS:
        return False
    return not (rest and rest[0] in _GROK_INFO_COMMANDS)


_AGENT_LAUNCH_START_REASON = ("A launched role cannot start another role through "
                              "scripts/agent_launch.py (template ADR 0063).")
# A launch-start deny on a line none of whose commands was read as a start also says what
# the rule could not read (#1861, #1654): code an interpreter or a shell runs
# (`_launch_code_reads`), a startup file, or a python heredoc's unread write. An agent took
# the bare reason for a false positive on a line that runs no launcher.
_AGENT_LAUNCH_UNREAD = (" No command of this line was read as a start: the rule could not "
                        "read {}, which may run the launcher.")
_LAUNCH_UNREAD_CODE = "the code `{}` runs"
_LAUNCH_UNREAD_PROGRAM = "a program word the shell computes"
_LAUNCH_UNREAD_STARTUP = "a startup file that a shell or python reads on this line"
_LAUNCH_UNREAD_HEREDOC = ("a python heredoc that hides the launcher's path or writes to a "
                          "path it computes")
# A subagent line that may write into the git directory (`_launch_git_dir_writes`) is denied
# with the kind of write the policy saw, not the launch-start reason: such a line need not
# name the launcher, and an agent took that reason for a false positive (#1286).
_GIT_DIR_WRITE_KINDS = {
    "destination": "a redirection or a program's destination",
    "link": "a link or bind of a source that may be the git directory",
    "code": "inline code on a line that names the git directory",
    "script": "a script the line writes or a variable names, or one given a path there",
}
_AGENT_GIT_DIR_WRITE_REASON = (
    "This line may write into the git directory through {}; change ordinary files with the "
    "Edit and Write tools, not the shell (template ADR 0063).")
# A deny of kind "code" also names the word that made the line name the git directory
# (`_launch_git_dir_code_word`, #1629): "(the word `.git/`)". Inline python that spells the
# word out, on a line that does not change into the git directory, names a stated form: the
# program rewritten as one the policy reads as a read (`_launch_python_read_literals`), which
# the policy judges again when it runs, so the form opens no route a write could take. A
# script file run by its path is no form: the policy does not read it, so it would hide a
# real write. Other code names no form, and says why.
_GIT_DIR_CODE_WORD = " (the word `{}`{})"
# A deny of kind "destination" names, the same way, the word the policy could not read
# (#1860, #1773): the destination, or the `cd` target that makes a relative destination a
# path in the git directory. A word that spells the git directory was read: no word is named.
_GIT_DIR_UNREAD_DESTINATION = ", a destination the policy cannot read"
_GIT_DIR_UNREAD_CD = ", a `cd` target the policy cannot read"
# A sed script denied for a value the policy cannot read names the sed the rule allows
# with such a value (`_launch_sed_sandboxed`, #1907). It is no stated form: the deny stays
# a full stop, and the reason says what a later line may be.
_GIT_DIR_UNREAD_SED = (
    ", a `sed` script that holds a value the policy cannot read, which may be a `w`, `r` "
    "or `e` command. Run the sandboxed `sed` on a line of its own: a bare `sed --sandbox` "
    "with such a value passes as the only command of its line, after plain `name=value;` "
    "assignments at most, each to a lowercase name or to one capital letter, with no pipe, list, group, background command or input "
    "redirection, at most one output redirection `>` or `>>` to a literal file, "
    "`--sandbox` as the first word after `sed`, the value inside a script typed as one "
    "double-quoted word, with nothing glued to the quotes, that starts with literal text "
    "or follows `-e`, every other word literal, no `*`, `?`, `[`, `{`, `~` or backslash "
    "outside quotes, and no other option but `-n`, `-E`, `-r`, `-s`, `-u`, `-z`, `-i` "
    "and `-e`")
_GIT_DIR_CODE_FORM = (
    " The form to use instead: the same inline python rewritten so that it writes no file and "
    "imports only {modules}, with every path a literal and the git directory named only in "
    "a literal it reads (`open(path)` or `open(path, 'r')`, `Path(path).read_text()` or "
    "`read_bytes()`, or a string an `in`, `==`, or `!=` test compares), run once. "
    + STATED_FORM_NOTE)
_GIT_DIR_CODE_BUILT = (
    " No form exists for it: code that builds the git directory's name from pieces hides "
    "the path it opens, so the policy cannot tell a read there from a write (#1203).")
_GIT_DIR_CODE_UNREAD = (
    " No form exists for it: the policy tells a read of the git directory from a write only "
    "in inline python on a line that does not change into the git directory (#1629).")
# The writes the launch rule denies because git may run what they write, which may start a
# role (#942): they need not name the launcher either, so each is denied with what it writes
# and the allowed route, and only a line that names, starts or copies the launcher keeps
# the launch-start reason (#1321). "hook" is a kind of `_launch_start_kind`, and "init" of
# `_launch_git_dir_writes`.
_GIT_PROGRAM_WRITE_KINDS = {
    "init": "into the git directory through a git init that copies a template directory",
    "hook": ("a git hook or a configuration file that git or gh reads (a file written, "
             "copied, moved or linked into the git directory or onto such a file, or the "
             "core.hooksPath setting)"),
}
_AGENT_GIT_PROGRAM_WRITE_REASON = (
    "This line may write {}, whose content may then run as a program; change ordinary files "
    "with the Edit and Write tools, not the shell, and leave hooks and git settings to the "
    "maintainer (template ADR 0063, template ADR 0068).")
# The unread python write is the one launch-rule reason that names a stated form (#1321):
# its form is the file tools, not the command run again, so it holds FILE_TOOLS_FORM, by
# which the deny-redo check of gate_on_stop.py (which holds a copy; a test compares them)
# tells it from a form that is a command, and ends with STATED_FORM_NOTE. A write into the
# git directory names no form: it stays a full stop.
FILE_TOOLS_FORM = "make every file change with the Edit and Write tools"
_AGENT_PYTHON_UNREAD_WRITE_REASON = (
    "This python heredoc writes a file at a path the policy cannot read from the line (a "
    f"path the program computes). The form to use instead: {FILE_TOOLS_FORM}, and run a "
    "script only to read files and run tests, never to write a file (template ADR 0063, "
    f"template ADR 0068). {STATED_FORM_NOTE}")


def _git_dir_write_reason(kind, command=None, program=None, unread=None):
    """The deny reason for a git-directory write of `kind`, from `_launch_git_dir_writes`. For
    kind "code" on the line `command`, it names the word that made the line name the git
    directory, and the stated form or why none exists (#1629): only inline python
    (`program`, the name `_launch_git_dir_writes` sets for it) that spells the word out
    names the form. For kind "destination", it names the word the policy could not read
    and what it is (`unread`, the pair `_launch_git_dir_writes` sets, #1860), a
    substitution shown as `$(...)` and the word cut at 80 characters."""
    if kind in _GIT_PROGRAM_WRITE_KINDS:
        return _AGENT_GIT_PROGRAM_WRITE_REASON.format(_GIT_PROGRAM_WRITE_KINDS[kind])
    what = _GIT_DIR_WRITE_KINDS[kind]
    if kind == "destination" and unread:
        word = unread[0].replace(_SUBSTITUTED, "$(...)")[:80]
        return _AGENT_GIT_DIR_WRITE_REASON.format(
            what + _GIT_DIR_CODE_WORD.format(word, unread[1]))
    found = _launch_git_dir_code_word(command) if kind == "code" and command else None
    if found is None:
        return _AGENT_GIT_DIR_WRITE_REASON.format(what)
    word, built = found
    if built:
        after = _GIT_DIR_CODE_BUILT
    elif program and _LAUNCH_PYTHON.fullmatch(program):
        after = _GIT_DIR_CODE_FORM.format(modules=", ".join(sorted(_LAUNCH_INERT_MODULES)))
    else:
        after = _GIT_DIR_CODE_UNREAD
    return (_AGENT_GIT_DIR_WRITE_REASON.format(what + _GIT_DIR_CODE_WORD.format(word, built))
            + after)


def _launch_start_reason(kind, unread=None):
    """The deny reason for a line `_launch_start_kind` reads as `kind` (#1321): the
    launch-start reason for a start or a copy of the launcher, else what the line writes.
    A start denied for code the rule could not read names that code (`unread`, what
    `_launch_start_kind` reports, #1861)."""
    if kind == "start":
        return _AGENT_LAUNCH_START_REASON + (
            _AGENT_LAUNCH_UNREAD.format(unread) if unread else "")
    if kind == "python":
        return _AGENT_PYTHON_UNREAD_WRITE_REASON
    return _git_dir_write_reason(kind)

_LAUNCHER = "agent_launch.py"
_LAUNCH_SUBCOMMAND = "start"
# The subcommands that start a role: `start`, and the hidden `supervise` that `start` runs
# detached, which starts the role a launch record names (#942).
_LAUNCH_SUBCOMMANDS = (_LAUNCH_SUBCOMMAND, "supervise")
_LAUNCH_SUBCOMMAND_WORD = re.compile(rf"\b(?:{'|'.join(_LAUNCH_SUBCOMMANDS)})\b")
# A subcommand word the shell still expands (a substitution, a variable, a glob, a brace), or
# one a substitution left empty: the policy cannot read it, so the launch rule denies it.
_LAUNCH_UNREAD_WORD = re.compile(r"^$|[$`*?\[{]")
# Programs that only read or print their words and never run them: a line made of these alone
# may name the launcher and its subcommand in its text (#905). `sed` (its `e` command), `rg`
# (`--pre`), `git grep` (`-O`), and every interpreter run words, so they are not here.
_LAUNCH_TEXT_PROGRAMS = frozenset({
    "cat", "head", "tail", "grep", "egrep", "fgrep", "wc", "nl", "echo", "printf", "ls", "diff",
    "cmp", "stat", "file"})
# Subcommands that carry a message or body: `gh pr comment --body`, `git commit -m`.
_LAUNCH_TEXT_SUBCOMMANDS = {
    "gh": frozenset({("pr", "comment"), ("pr", "create"), ("pr", "edit"), ("pr", "review"),
                     ("issue", "comment"), ("issue", "create"), ("issue", "edit")}),
    "git": frozenset({("commit",)}),
}
# Programs that write the data they are given and run none of it: on a line of text commands,
# `mkdir` makes the directories it names and `tee` copies its input to the files it names, so
# the text the line carries stays data (#1036).
_LAUNCH_DATA_WRITERS = frozenset({"mkdir", "tee"})
# `sort` and `uniq` options that only order, filter, or count lines (#1161): never `-o`, a
# temporary directory, a compressor program, or a file list, and no word the shell expands.
_LAUNCH_SORT_OPTION = re.compile(r"-[bdfgiMhnRrsuVz]+|-[kt][\w.,:;|/-]+")
_LAUNCH_UNIQ_OPTION = re.compile(r"-[cdDiuz]+|-[fsw]\d+")
# Variables a text line may not assign beside the `_refused_assignment` ones (#1161): the
# editor, pager, and browser a git or gh text subcommand runs, and the directories `cd`
# reads, so an assignment on a text line changes no program and no place.
_LAUNCH_LINE_REFUSED = frozenset({
    "EDITOR", "VISUAL", "PAGER", "MANPAGER", "BROWSER", "LESSOPEN", "LESSCLOSE", "PWD",
    "OLDPWD"})


# What a parameter transformation scan stops on: a `${`, its end, and the `@` that may follow.
_TRANSFORM_MARKS = re.compile(r"\$\{|[}@]")


def _parameter_transformation(command):
    """Whether `command` may hold a parameter transformation (`${x@P}` expands a prompt
    string, which runs its substitutions): an `@` after a `${` with no `}` between, as the
    expression `\\$\\{[^}]*@` finds it, read in one pass (#1027: that expression reads the rest
    of the line again at each `${`, which is quadratic on a line of unclosed ones)."""
    opened = False
    for mark in _TRANSFORM_MARKS.finditer(command):
        text = mark.group()
        if text == "@":
            if opened:
                return True
        else:
            opened = text == "${"
    return False


# The shared guard (#1058). bash reads `${...}`, `$[...]`, `((...))`, and an extglob pattern
# (`@(...)`, `?(`, `*(`, `+(`, `!(`) to the matching bracket, so a `#` there is no comment and
# a `<<` no heredoc (#969); _split and the word lexer follow them for those two
# (_track_construct, #974). What they still read otherwise than bash, _split records in the
# evaluation's _Reading: an operator inside `${...}`, `$[...]`, or an extglob group (a `;` in
# `${x:-;}`, an extglob group's `(` and `|`), which bash keeps in the word; a quote inside a
# double-quoted `${...}` or `$[...]`, which bash's parser reads as a quote; and a `$(` body
# whose heredoc or comment moves the end _closing_paren finds (_substitution_end). Every rule
# then judges a line holding one of them and a program a deny or ask rule judges as
# unreadable (_names_gated), and the launch text exemption refuses a line with any of these
# openers and a substitution, as it did before (#905).
_CONSTRUCT_OPENERS = re.compile(r"\$[{\[]|\(\(|[@?*+!]\(")
# The programs the shared rules judge on their first word, beside the role starters
# (the Grok Build agent host `cursor-agent`, `agent`, `agy`, `grok`) whose rules read it; _names_gated adds those of the
# configured, extra, and project rules.
_RULE_ANCHOR = re.compile(r"(?:\(\?\w+\))?(?:\^|\\A)")
_RULE_NAME = r"(?:[\w+-]|\\[.+-])+"
_RULE_PROGRAM = re.compile(
    rf"{_RULE_ANCHOR.pattern}(\((?:{_RULE_NAME}(?: {_RULE_NAME})*\|)*{_RULE_NAME}"
    rf"(?: {_RULE_NAME})*\)|{_RULE_NAME})")
_ROLE_STARTERS = frozenset({"cursor-agent", "agent", "agy", "grok"})


def _unmodelled(command):
    """The first construct of `command` the policy may read otherwise than bash, as a reason
    names it, or None (the shared guard, #1058). Inside an evaluation, the parse of the line
    has recorded it (see _Reading); outside one, the line is parsed for it."""
    reading = getattr(_lexed, "reading", None)
    if reading is not None:
        return reading.unmodelled if reading.tracked else None
    _lexed.reading = _Reading(True)
    try:
        _commands(command)
        return _lexed.reading.unmodelled
    finally:
        _lexed.reading = None


def _rule_programs(rules):
    """The programs `rules` judge on their first word, or None when one of them starts with
    no program the policy can read, which then counts for any line. A rule that matches
    anywhere in a command (`verdicts\\.jsonl`) names none: _names_gated reads it on the line."""
    programs = set()
    for rule in rules:
        if not _RULE_ANCHOR.match(rule.pattern):
            continue
        match = _RULE_PROGRAM.match(rule.pattern)
        if match is None:
            return None
        names = match.group(1).replace("\\", "").strip("()").split("|")
        programs.update(name.split()[0] for name in names)
    return programs


_SHARED_PROGRAMS = frozenset(_rule_programs(SHARED_RULES)) | _ROLE_STARTERS


def _names_gated(command, commands, rules, agent):
    """Whether a line holds a program a deny or ask rule judges, for the shared guard: a
    command of `commands` that runs one, or, when the guard's construct may hide whole
    commands (see _Reading), one named anywhere in the line once quotes and backslashes are
    gone. A rule that matches anywhere in a command counts when it matches the line, and the
    signal commands count for a subagent (#1058)."""
    extra = _rule_programs(rule for rule in rules if rule not in SHARED_RULES)
    if extra is None:
        return True
    if any(re.search(rule.pattern, command) for rule in rules
           if not _RULE_ANCHOR.match(rule.pattern)):
        return True
    programs = _SHARED_PROGRAMS | extra
    if agent is not None:
        programs |= _SIGNAL_COMMANDS | _PRIVILEGE_RUNNERS
    if any(c.words and os.path.basename(c.words[0]) in programs for c in commands):
        return True
    reading = getattr(_lexed, "reading", None)
    if reading is None or not reading.hides:
        return False
    names = "|".join(map(re.escape, sorted(programs, key=len, reverse=True)))
    return bool(re.search(rf"(?<![\w-])(?:{names})(?!\w)", re.sub(r"[\\'\"]", "", command)))
# The launcher named in any text: its file or its module (`scripts.agent_launch`), not glued
# to another word character (`test_agent_launch` is another file), in any case, as a
# case-insensitive file system opens it (#942).
_LAUNCH_NAME = re.compile(r"(?<!\w)agent_launch(?!\w)", re.IGNORECASE)
# The launcher as a word: `python3 -m scripts.agent_launch`, `-mscripts.agent_launch`.
_LAUNCH_MODULE = re.compile(r"(?:-[A-Za-z]*m)?(?:[\w.]*\.)?agent_launch", re.IGNORECASE)
# Interpreters that read code from a string, from standard input, or from a file the line
# names: one that names the launcher in that code can run it with any subcommand (#942).
_LAUNCH_PYTHON = re.compile(r"(?:\w*python|pypy)[\w.-]*")
_LAUNCH_CODE_PROGRAMS = frozenset({
    "perl", "ruby", "irb", "node", "nodejs", "bun", "deno", "php", "lua", "luajit", "Rscript",
    "tclsh", "julia", "pwsh", "osascript", "awk", "gawk", "mawk", "nawk", "fish", "csh",
    "tcsh", "mksh", "yash", "ash", "busybox", "toybox", "xonsh", "nu", "elvish", "vim", "vi",
    "nvim", "ex", "view", "emacs", "gdb", "lldb", "expect", "make", "gmake", "ssh"})
_LAUNCH_STDIN = frozenset({"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"})
# A script word that names an open file descriptor, not a file (round 3 of PR #1212): the
# shell or python reads code from whatever a redirection opened there (`bash /dev/fd/3
# 3< x`), so the launch and git-directory rules read it as code fed on standard input.
_LAUNCH_FD_SCRIPT = re.compile(r"-|/dev/stdin|/dev/fd/\d+|/proc/[^/]+/fd/\d+")


def _launch_fd_word(word, dirs=()):
    """Whether a script word names an open descriptor (`_LAUNCH_FD_SCRIPT`) however it is
    spelled (round 5 of PR #1212): the word normalised (`/dev//fd/3`, `///dev/fd/3`,
    `/dev/./fd/3`), and a relative word joined to each directory in `dirs`, the absolute
    directories the line changes to (`cd /dev && bash fd/3`)."""
    def fd(path):
        path = posixpath.normpath(path)
        return bool(_LAUNCH_FD_SCRIPT.fullmatch(
            "/" + path.lstrip("/") if path.startswith("/") else path))
    if word == "-" or fd(word):
        return True
    return not word.startswith("/") and any(fd(posixpath.join(d, word)) for d in dirs)


def _launch_fd_dirs(commands):
    """The absolute directories the commands of a line change to, by `cd`, `pushd`, or a
    prefix's `env -C` (round 5 of PR #1212): a relative script word there may name a
    descriptor (`_launch_fd_word`)."""
    found = []
    for c in commands:
        # Only a `cd` or `pushd` has its words read (#1502).
        if c.words and c.words[0] in ("cd", "pushd"):
            found += _launch_operands(list(c.words))[-1:]
        found += _launch_chdirs(c.prefix)
    return tuple(d for d in found if d.startswith("/"))


# What makes a shell or python run a startup file before its command (round 3 of PR
# #1212): `BASH_ENV` or `PYTHONSTARTUP` set on the line, `ENV` set on a line that runs a
# shell interactively (round 5: only an interactive POSIX shell reads it), and bash's
# `--rcfile` or `--init-file`. On a line that names the launcher or the git directory,
# that file is code the policy does not read.
_LAUNCH_STARTUP_VARIABLE = re.compile(r"(?:BASH_ENV|PYTHONSTARTUP)\+?=")
_LAUNCH_ENV_VARIABLE = re.compile(r"ENV\+?=")
_LAUNCH_STARTUP_OPTION = re.compile(r"--(?:rcfile|init-file)(?:=.*)?")
# Words that may stand before an assignment the shell or a program applies to the
# environment: other assignments, options, durations, and the programs that set one
# (`env`, `export`, `declare -x`) or run the next word as a command.
_LAUNCH_ASSIGNING = frozenset({"export", "declare", "typeset", "readonly", "local"}) | _WRAPPERS
_LAUNCH_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
_LAUNCH_DURATION = re.compile(r"[\d.]+[smhd]?")


def _launch_startup_file(command):
    """Whether the line `command` sets a startup file a shell or python runs (round 3 of PR
    #1212): in any segment or substitution, `BASH_ENV=` or `PYTHONSTARTUP=` as an
    assignment before the command or as an operand of `env`, `export`, or `declare` (only
    assignments, options, and those programs stand before it), `ENV=` so placed on a line
    that also runs a shell interactively (round 5: `-i`, or neither a script nor `-c`), or
    a shell given `--rcfile` or `--init-file`. A shell's `-c` string and the words of
    `eval` are read as a line too. A program that prints the name (`echo BASH_ENV=x`) sets
    nothing, and `ENV=` before python, git, or a shell running a script or `-c` is a
    project setting, not a startup file."""
    found = set()
    return _launch_startup_scan(command, 0, found) or {"env", "interactive"} <= found


def _launch_startup_scan(command, depth, found):
    """`_launch_startup_file` of one line: True for a startup file whatever else the line
    runs, and `found` gains "env" for an `ENV=` it sets and "interactive" for a shell it
    runs interactively."""
    segments, substitutions = _split(command, True, {}, {})
    for text in itertools.chain(segments, substitutions):
        words = _shell_words(text)
        for k, word in enumerate(words):
            name = os.path.basename(word)
            if _LAUNCH_STARTUP_VARIABLE.match(word):
                return True
            if _LAUNCH_ENV_VARIABLE.match(word):
                found.add("env")
            if name == "eval":
                if depth < 3 and _launch_startup_scan(" ".join(words[k + 1:]), depth + 1,
                                                      found):
                    return True
                break
            if name in _SHELLS:
                rest = words[k + 1:]
                if any(_LAUNCH_STARTUP_OPTION.fullmatch(w) for w in rest):
                    return True
                if _launch_interactive_shell(words[k:]):
                    found.add("interactive")
                code = [rest[i + 1] for i, w in enumerate(rest[:-1])
                        if w[:1] == "-" and w[1:2] != "-" and "c" in w[1:]]
                if depth < 3 and any(_launch_startup_scan(c, depth + 1, found)
                                     for c in code[:1]):
                    return True
                break
            if not (_LAUNCH_ASSIGNMENT.match(word) or word[:1] in ("-", "+")
                    or name in _LAUNCH_ASSIGNING or _LAUNCH_DURATION.fullmatch(word)):
                break
    return False


def _launch_interactive_shell(words):
    """Whether the shell command `words` may run interactively, so it reads `ENV` (round 5
    of PR #1212): an `-i` among its short options, or neither a `-c` nor a script operand."""
    argv = _launch_argv(words)[0]
    k = 1
    while k < len(argv):
        word = argv[k]
        if word == "--":
            k += 1
            break
        if word[:1] not in ("-", "+") or word in ("-", "+"):
            break
        if not word.startswith("--") and "i" in word[1:]:
            return True
        if not word.startswith("--") and "c" in word[1:]:
            return False
        k += 2 if word in _LAUNCH_SHELL_VALUE_OPTIONS else 1
    return k >= len(argv)

# Programs that write a file from their operands: with the launcher as a source, the copy
# runs under another name (#942). `sed` writes with its `w` command or `-i`.
_LAUNCH_COPY_PROGRAMS = frozenset({
    "cp", "ln", "link", "install", "rsync", "mv", "scp", "dd", "tee", "sponge", "ditto", "tar",
    "cpio", "pax", "zip"})
_LAUNCH_SED_WRITE = re.compile(r"(?<![\w\\])[wW]\s*[^\s;}]|^-[a-zA-Z]*i|^--in-place")
# Programs that only print their words: what they name is text, not a source file.
_LAUNCH_PRINTERS = frozenset({"echo", "printf"})
# Commands whose output is never the launcher's content, only a test, a count, a diff, a
# blame, or numbered lines: a line made only of these writes no copy, so a Reviewer can save
# `git diff -- <launcher>` or `grep -n` on the launcher to a file (#942, as #930 did for text).
_LAUNCH_NO_CONTENT = frozenset({"[", "[[", "test", "wc"}) | _LAUNCH_PRINTERS
_LAUNCH_NO_CONTENT_GIT = frozenset({"diff", "log", "blame", "status", "shortlog", "ls-files"})
# git global options that change no output, and the diff options that run a program on the
# file (an external diff, a textconv filter), whose output may be the file itself.
_LAUNCH_GIT_QUIET_OPTIONS = frozenset({"--no-pager", "-P", "--no-optional-locks"})
_LAUNCH_GIT_RUN_OPTION = re.compile(r"^--(?:ext-diff|textconv)")
# grep options that print a count, file names, nothing, or a line number before each line, the
# short options that take an argument, and the long options known to take none.
_LAUNCH_GREP_SUMMARY = frozenset({"c", "l", "L", "q", "--count", "--files-with-matches",
                                  "--files-without-match", "--quiet", "--silent"})
_LAUNCH_GREP_NUMBERED = frozenset({"n", "--line-number"})
_LAUNCH_GREP_ARGUMENT = frozenset("efmABCdD")
_LAUNCH_GREP_FLAGS = _LAUNCH_GREP_SUMMARY | _LAUNCH_GREP_NUMBERED | {
    "--recursive", "--dereference-recursive", "--ignore-case", "--no-ignore-case",
    "--fixed-strings", "--extended-regexp", "--basic-regexp", "--perl-regexp", "--word-regexp",
    "--line-regexp", "--no-filename", "--with-filename", "--only-matching", "--invert-match",
    "--no-messages", "--no-line-number", "--text", "--null"}
# A git hook, or the setting that moves the hooks: either makes the next git command run any
# program (#942).
_LAUNCH_HOOKS_PATH = re.compile(
    r"\.git/[/.]*hooks(?![\w.-])|--git-path[=\s]+['\"]?hooks(?![\w.-])"
    r"|(?:--git-(?:common-)?dir|GIT_(?:COMMON_)?DIR)\b[^\n;&|]*?/hooks(?![\w.-])",
    re.IGNORECASE)
_LAUNCH_HOOKS_KEY = re.compile(r"hookspath", re.IGNORECASE)
# A glob character, a word the shell expands, and the bash character classes the policy reads
# exactly; `upper` and `lower` take both cases, as the rule ignores case (#942).
_LAUNCH_GLOB_CHARS = re.compile(r"[*?\[]")
_LAUNCH_EXPANDS = re.compile(r"[$`]")
_LAUNCH_GLOB_CLASSES = {
    "alpha": "a-zA-Z", "upper": "a-zA-Z", "lower": "a-zA-Z", "digit": "0-9",
    "alnum": "a-zA-Z0-9", "xdigit": "0-9a-fA-F", "word": r"\w", "space": r"\s",
    "blank": r" \t"}
# Commands that change directory: a `cd` into the git directory makes a later relative
# path a path in it (#942).
_LAUNCH_NAVIGATION = frozenset({"cd", "pushd", "popd"})
# git config actions that only read, and those that write: a read of the hooks key moves no
# hook (#942).
_LAUNCH_CONFIG_READS = frozenset({
    "--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color", "--get-colorbool",
    "-l", "--list", "get", "list"})
_LAUNCH_CONFIG_EDITS = frozenset({
    "--add", "--unset", "--unset-all", "--replace-all", "--rename-section", "--remove-section",
    "-e", "--edit", "set", "unset", "edit", "rename-section", "remove-section"})
# Text in a git configuration write that the policy cannot read as plain (an escape, a format,
# a variable, a substitution, a brace or a glob), and the keys whose value runs a program or
# loads more configuration: a write with either is a hook write (#942).
_LAUNCH_CONFIG_UNREAD = re.compile(r"[\\$`%{*?]")
_LAUNCH_CONFIG_RISKY = re.compile(
    r"hook|fsmonitor|editor|pager|alias|command|cmd|askpass|program|textconv|external|filter"
    r"|include|helper|tool|exec|driver|proxy|pack|vcs|allow|clean|smudge|process|sequence|!",
    re.IGNORECASE)
_LAUNCH_CONFIG_PRINTERS = frozenset({"echo", "printf", "cat"})
# Programs and subcommands that only read: a line of these may name the hooks (#942).
_LAUNCH_READERS = _LAUNCH_TEXT_PROGRAMS | {"rg", "jq", "sort", "uniq", "cut", "tr", "gh"}
_LAUNCH_GIT_READERS = frozenset({
    "log", "show", "diff", "status", "grep", "blame", "rev-parse", "ls-files", "ls-tree",
    "cat-file", "shortlog", "describe", "commit"})
# A git or gh configuration file: git commit runs its editor, fsmonitor, signing program, or
# hooks from it, gh its editor (#942). A worktree's `.git` file names the git directory.
_LAUNCH_CONFIG_FILE = re.compile(
    r"(?:^|/)(?:\.?gitconfig|\.git(?:/+(?:[^/]+/+)*config(?:\.worktree)?)?|git/+config"
    r"|gh/(?:config|hosts)\.yml)$", re.IGNORECASE)


def _launch_path_forms(word):
    """A path word as typed and lexically normalised (second review of PR #1101): `./` and
    `//` collapsed and each `..` resolved against the component before it
    (`os.path.normpath`), so `~/.config/git/./config`, `gh//config.yml`, and
    `.git/x/../hooks` are read as the files they name. A test matches either form, so the
    normal form only adds matches. The patterns match the end of a path, which a `~` or
    `$HOME` before it does not change, so neither is expanded: the policy reads no
    environment."""
    normal = os.path.normpath(word) if word else word
    return (word,) if normal == word else (word, normal)


def _launch_config_file(word):
    """Whether a path word, in either form of `_launch_path_forms`, is a git or gh
    configuration file (`_LAUNCH_CONFIG_FILE`)."""
    return any(_LAUNCH_CONFIG_FILE.search(form) for form in _launch_path_forms(word))


def _launch_file_compiles(words):
    """Whether a command is `file` with `-C` or `--compile` (#1892): it then writes a
    compiled magic file, `<name>.mgc`, for the magic file `-m` names, and is no program
    that only reads. The option is `-C` in any cluster of short options, or `--compile`
    or a prefix getopt accepts for it; a word that only may be one (the value `-m` takes
    glued to it) counts too."""
    return bool(words) and words[0] == "file" and any(
        _launch_long_option(word, "--compile") is not None if word.startswith("--")
        else word.startswith("-") and "C" in word for word in list(words)[1:])


def _launch_text_only(words):
    """Whether the command's words are only read or printed, never run (#905).

    The program is its first word as typed, a bare name: one named by a path may be any
    program (`/tmp/cat` a copy of python3), and an assignment before it (`PATH=`) is no text
    program. `printf` with an option (`-v` assigns a variable) or a format the shell expands
    is not text either. `sort` and `uniq` are text when their options only order or count
    lines (`_launch_filter`, #1161).
    """
    name = words[0] if words else ""
    if name == "printf":
        return len(words) > 1 and not (words[1].startswith("-")
                                       or _LAUNCH_UNREAD_WORD.search(words[1]))
    if _launch_file_compiles(words):
        return False
    if name in ("sort", "uniq"):
        return _launch_filter(words)
    if name in _LAUNCH_TEXT_PROGRAMS:
        return True
    return any(tuple(words[1:1 + len(sub)]) == sub
               for sub in _LAUNCH_TEXT_SUBCOMMANDS.get(name, ()))


def _launch_filter(words):
    """Whether a `sort` or `uniq` only orders, filters, or counts the lines it reads (#1161):
    each option is one of `_LAUNCH_SORT_OPTION` or `_LAUNCH_UNIQ_OPTION`, no word holds an
    expansion or a glob (it could become `-o file`), and a `uniq` names one input at most
    (its second operand is the file it writes)."""
    option = _LAUNCH_SORT_OPTION if words[0] == "sort" else _LAUNCH_UNIQ_OPTION
    operands = [w for w in words[1:] if not w.startswith("-") or w == "-"]
    return (not any(_LAUNCH_UNREAD_WORD.search(w) for w in words[1:])
            and all(option.fullmatch(w) for w in words[1:] if w not in operands)
            and (words[0] == "sort" or len(operands) <= 1))


def _launch_quiet(words):
    """Whether a segment of a text line changes only the shell's own state (#1161): a bare
    `cd`, `pushd`, or `popd` with no option and at most one literal directory, or literal
    assignments (`_LITERAL_ASSIGNMENT`) to variables no program reads for a program to run,
    a library or module to load, or a directory to change to (`_refused_assignment`,
    `_LAUNCH_LINE_REFUSED`, and the role markers, which their own rule judges)."""
    if not words:
        return False
    if words[0] in _LAUNCH_NAVIGATION:
        return len(words) <= 2 and not any(
            w.startswith(("-", "+")) or _LAUNCH_UNREAD_WORD.search(w) for w in words[1:])
    for word in words:
        match = _LITERAL_ASSIGNMENT.match(word)
        if not match or _launch_refused_name(match.group(1)):
            return False
    return True


def _launch_refused_name(name):
    """Whether a text line may not assign the variable `name` (see _launch_quiet)."""
    return (_refused_assignment(name) or name.upper() in _LAUNCH_LINE_REFUSED
            or name in ROLE_VARIABLES)


def _launch_assigned_paths(words, values):
    """The spellings of the path words `words` once the variables a text line assigns
    (`values`: a name to its literal values) are replaced, or None when a word keeps an
    expansion no assignment of the line spells (#1161)."""
    spellings = []
    for word in words:
        forms = [word]
        for _ in range(4):
            expanded = []
            for form in forms:
                match = _LAUNCH_VARIABLE.search(form)
                if match is None:
                    expanded.append(form)
                    continue
                name = match.group(2) or match.group(1)
                if name not in values:
                    return None
                expanded += [form[:match.start()] + v + form[match.end():]
                             for v in values[name]]
            forms = expanded[:64]
        if any(_LAUNCH_VARIABLE.search(form) for form in forms):
            return None
        spellings += forms
    return spellings


def _launch_quiet_line(command, commands, segments, quiet, programs):
    """Whether a text line with `quiet` segments (`_launch_quiet`) stays one (#1161).

    No git or gh text subcommand stands on it: `git commit` runs the hooks of the directory
    a `cd` reaches, and an editor a variable may name. After a `cd`, the line writes nothing:
    no redirection into a file, no `mkdir` or `tee`, no python program, since a relative path
    may then be in the git directory or a configuration file. A path the line writes through
    a variable it assigns is read with each value the line gives it, and is no path in the
    git directory (a `.git` component or a `hooks` one) and no git or gh configuration file;
    a variable the line does not assign keeps it out."""
    if any(c.words and c.words[0] in _LAUNCH_TEXT_SUBCOMMANDS for c in commands):
        return False
    targets = _launch_redirects(_launch_line_texts(command, commands, segments))[0]
    if any(unread and not _LAUNCH_VARIABLE.search(t) for t, unread in targets):
        return False
    writes = [t for t, _ in targets] + [
        w for c in commands if c.words and c.words[0] in _LAUNCH_DATA_WRITERS
        for w in c.words[1:] if not w.startswith("-")] + [
        w for c in commands if _launch_sed_in_place(c.words) for w in _launch_sed_files(c.words)]
    if any(_shell_words(s)[0] in _LAUNCH_NAVIGATION for s in quiet):
        return not (writes or programs)
    values = {}
    for segment in quiet:
        for word in _shell_words(segment):
            name, _, value = word.partition("=")
            values.setdefault(name, []).append(value)
    spellings = _launch_assigned_paths(writes, values)
    return spellings is not None and not any(
        _launch_config_file(path) or any(
            _launch_glob_names(part, ".git") or _launch_glob_names(part, "hooks")
            for part in form.split("/"))
        for path in spellings for form in _launch_path_forms(path))


def _launch_start_words(words):
    """Whether a command's words may run `agent_launch.py start` (template ADR 0063, #905).

    The launcher is a word whose basename is `agent_launch.py`, wherever it stands, so an
    interpreter, its options, `env`, and any runner before it change nothing; `start` or the
    hidden `supervise` (or an abbreviation of either) among the words after it, or a subcommand the policy cannot read, is a
    start. A word that holds both the launcher and the subcommand in its text is code given as
    one string (`python3 -c`, `perl -e`), so it is a start too.

    The words are read through the kept answers of a _Words view (`_next_index`), so each
    command of a chain, whose words are the rest of the line, costs no pass over them.
    """
    index = _next_index(words, 0, _launch_start_word)
    while index < len(words):
        if not _launch_names(words[index]):
            return True
        if _any_word(words[index + 1:], _launch_subcommand_word):
            return True
        subcommand = _next_index(words, index + 1, _launch_plain_word)
        if subcommand < len(words) and _LAUNCH_UNREAD_WORD.search(words[subcommand]):
            return True
        index = _next_index(words, index + 1, _launch_start_word)
    return False


def _launch_start_word(words, i):
    """Whether a word names the launcher, or holds both the launcher and the subcommand."""
    word = words[i]
    return _launch_names(word) or bool(
        _LAUNCH_NAME.search(word) and _LAUNCH_SUBCOMMAND_WORD.search(word))


def _launch_subcommand_word(words, i):
    """Whether a word abbreviates a launcher subcommand (three letters or more)."""
    word = words[i]
    return len(word) >= 3 and any(sub.startswith(word) for sub in _LAUNCH_SUBCOMMANDS)


def _launch_plain_word(words, i):
    """Whether a word is no option."""
    return not words[i].startswith("-")


def _launch_names_word(words, i):
    """_launch_names of one word, as a test for _any_word."""
    return _launch_names(words[i])


def _launch_text(words):
    """" ".join(words), written from the kept text of a _Words view (#942)."""
    if isinstance(words, _Words):
        return words.text(str)
    return " ".join(words)


# What every match of the patterns searched in a line's text holds, in any case (#1502):
# `.git`, `git-` or `git_` and `hooks` for _LAUNCH_GIT_DIR_MENTION, `hooks` for
# _LAUNCH_HOOKS_PATH and _LAUNCH_HOOKS_KEY, `agent_launch` for _LAUNCH_NAME, and the words
# _LaunchLine.dotglob looks for. None holds a blank, so a match of the joined text holds one
# within one of the texts it joins.
_LAUNCH_SEARCHED = re.compile(r"\.git|git[-_]|hooks|agent_launch|dotglob|globignore",
                              re.IGNORECASE)


def _launch_searched_text(command, commands):
    """The text the launch-start rules search for the git directory, the hooks, and the
    launcher (`_LAUNCH_SEARCHED`): the line and the _launch_text of each command's words,
    joined by newlines, or "" when none of them holds `_LAUNCH_SEARCHED`, so no search of
    the joined text can match (#1502). The check reads the text of each _Words base once,
    a view's text being a slice of it, and each view's head: a chain of runners, whose
    commands are views of the same words, is not written out once per command, which cost
    the square of its length. A line that may match is joined in full as before."""
    held = {}

    def holds(words):
        if not isinstance(words, _Words):
            return _LAUNCH_SEARCHED.search(" ".join(words)) is not None
        if words.start < words.stop:
            key = id(words.base)
            if key not in held:
                held[key] = _LAUNCH_SEARCHED.search(words.base.text(str)[0]) is not None
            if held[key]:
                return True
        return _LAUNCH_SEARCHED.search(" ".join(words.head)) is not None

    if not (_LAUNCH_SEARCHED.search(command) or any(holds(c.words) for c in commands)):
        return ""
    return "\n".join(itertools.chain((command,), (_launch_text(c.words) for c in commands)))


class _ClassEnds:
    """`pattern.find(kind + "]", start)` for _launch_glob, from a table of the next end of
    each kind, made the first time that kind is looked for, so each look is one step."""

    def __init__(self, pattern):
        self.pattern, self.tables = pattern, {}

    def find(self, kind, start):
        table = self.tables.get(kind)
        if table is None:
            n, end = len(self.pattern), -1
            table = [-1] * (n + 2)
            for k in range(n - 2, -1, -1):
                if self.pattern[k] == kind and self.pattern[k + 1] == "]":
                    end = k
                table[k] = end
            self.tables[kind] = table
        return table[start] if start < len(table) else -1


@functools.lru_cache(maxsize=256)
def _launch_glob(pattern):
    """A bash glob as a regular expression, ignoring case (#942): `*`, `?`, a backslash
    escape, and bracket expressions with `!` or `^` negation, ranges, and character classes.
    A bracket the policy cannot read exactly (an equivalence class, a collating symbol, an
    unknown class, a reversed range) matches any character, so the pattern matches at least
    what bash matches; an unclosed `[` is a literal character, as bash reads it.

    The scan stays linear in the pattern (#1058): a bracket scan that reaches a place an
    earlier unclosed one went through goes the same way, so it stops there as unclosed
    (`unclosed`), and a class name's end is looked for once per place (`_ClassEnds`)."""
    out, i, n = [], 0, len(pattern)
    unclosed, ends = set(), _ClassEnds(pattern)
    while i < n:
        ch = pattern[i]
        i += 1
        if ch == "*":
            out.append(".*")
        elif ch == "?":
            out.append(".")
        elif ch == "\\" and i < n:
            out.append(re.escape(pattern[i]))
            i += 1
        elif ch == "[":
            negate = i < n and pattern[i] in "!^"
            k = i + negate
            items, approximate, closed, first = [], False, False, True
            visited = []
            while k < n:
                if not first:
                    if k in unclosed:
                        break
                    visited.append(k)
                c = pattern[k]
                if c == "]" and not first:
                    closed = True
                    break
                first = False
                if c == "[" and pattern[k + 1:k + 2] in (":", "=", "."):
                    kind = pattern[k + 1]
                    end = ends.find(kind, k + 2)
                    if end >= 0:
                        name = pattern[k + 2:end]
                        if kind == ":" and name in _LAUNCH_GLOB_CLASSES:
                            items.append(_LAUNCH_GLOB_CLASSES[name])
                        else:
                            approximate = True
                        k = end + 2
                        continue
                if c == "\\" and k + 1 < n:
                    c, k = pattern[k + 1], k + 1
                if k + 2 < n and pattern[k + 1] == "-" and pattern[k + 2] != "]":
                    low, high = c, pattern[k + 2]
                    if low <= high:
                        items.append(f"{re.escape(low)}-{re.escape(high)}")
                    else:
                        approximate = True
                    k += 3
                    continue
                items.append(re.escape(c))
                k += 1
            if not closed:
                unclosed.update(visited)
                out.append(re.escape("["))
                continue
            i = k + 1
            if approximate or not items:
                out.append(".")
            else:
                out.append(f"[{'^' if negate else ''}{''.join(items)}]")
        else:
            out.append(re.escape(ch))
    return re.compile("".join(out), re.IGNORECASE | re.DOTALL)


def _launch_glob_names(pattern, name):
    """Whether a word, read as a bash glob, names `name`: the same text in any case, or a glob
    that matches it and keeps part of it once each `*` is gone (`ho*`, `h?oks`, `[h]ooks`,
    `??????[l]*`), so a bare `*` does not count (#942). A leading `.` in `name` must be
    matched by the pattern's first character, as bash matches hidden files."""
    if pattern.lower() == name.lower():
        return True
    if not _LAUNCH_GLOB_CHARS.search(pattern) or not pattern.replace("*", ""):
        return False
    if name.startswith(".") and pattern[0] in "*?":
        return False
    return bool(_launch_glob(pattern).fullmatch(name))


def _launch_names(word):
    """Whether a word names the launcher itself (#905, #942): a path whose basename is
    `agent_launch.py`, the module (`scripts.agent_launch`, `-mscripts.agent_launch`), or a
    glob the launcher matches as bash matches it (`agent_l*.py`, `??????[l]*`) that keeps
    part of its name once each `*` is gone, so `*.py` alone does not count. Case is ignored,
    as a case-insensitive file system opens the file."""
    base = os.path.basename(word)
    if base.lower() == _LAUNCHER or _LAUNCH_MODULE.fullmatch(word):
        return True
    if not _LAUNCH_GLOB_CHARS.search(base):
        return False
    literal = base.replace("*", "")
    if literal.lower().endswith(".py"):
        literal = literal[:-3]
    return bool(literal) and any(_launch_glob(base).fullmatch(name)
                                 for name in (_LAUNCHER, _LAUNCHER[:-3]))


def _launch_python_mode(words, dirs=()):
    """How a python command gets its code: "code" (`-c`), "stdin" (no script, `-`, or
    `/dev/stdin`), "module" (`-m`), or "script" (a file it names) (#942)."""
    return _launch_python_script(words, dirs)[0]


def _launch_python_script(words, dirs=()):
    """`_launch_python_mode` of a python command, and the index of the word it runs as its
    script, or None (#1203). It reads the command's `_launch_argv`, so a redirection is
    never its script (`python3 < x` reads standard input, second review of PR #1212)."""
    argv, at, _ = _launch_argv(words)
    mode, k = _launch_python_argv(argv, dirs)
    return mode, None if k is None else at[k]


def _launch_python_argv(words, dirs=()):
    """`_launch_python_script` of a command's `_launch_argv`, with the index in it."""
    k = 1
    while k < len(words):
        word = words[k]
        if word == "--":
            k += 1
            break
        if not word.startswith("-") or word == "-":
            break
        if not word.startswith("--"):
            for i, flag in enumerate(word[1:], 1):
                if flag == "c":
                    return "code", None
                if flag == "m":
                    return "module", None
                if flag in "WX":
                    k += i == len(word) - 1
                    break
        elif word == "--check-hash-based-pycs":
            k += 1
        k += 1
    if k >= len(words) or _launch_fd_word(words[k], dirs):
        return "stdin", None
    return "script", k


# Shell options that take the next word as their value.
_LAUNCH_SHELL_VALUE_OPTIONS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})


def _launch_script_run(words, dirs=()):
    """The index of the script file a command runs, or None (#1203): a python script, the
    script a shell runs, or the file `source` or `.` reads (`.` is an empty program word). A
    shell given `-c` or reading standard input runs no script file, and neither does any
    other program. It reads the command's `_launch_argv` and returns an index in `words`:
    a redirection is never the script, so `sh < x`, `bash 0< x`, and `sh 2>/dev/null x`
    are judged as a shell reading standard input or running `x` (second review of PR
    #1212). A command whose program runs no script file (`_launch_script_program`) returns
    None before its words are read, so a chain of runners costs no more than its length
    (#1502)."""
    if not _launch_script_program(words):
        return None
    argv, at, _ = _launch_argv(words)
    k = _launch_argv_script(argv, dirs)
    return None if k is None else at[k]


def _launch_script_program(words):
    """Whether the program word of `words` may run a script file (`_launch_argv_script`):
    python, a shell, `source`, or an empty program word (`.`), and an empty command, whose
    reading is cheap (#1502). `_launch_argv` always keeps the program word first, so any
    other program runs no script whatever its other words hold, and `_launch_script_run`
    need not read them."""
    name = os.path.basename(words[0]) if words else ""
    return (not name or name == "source" or name in _SHELLS
            or _LAUNCH_PYTHON.fullmatch(name) is not None)


def _launch_argv_script(words, dirs=()):
    """`_launch_script_run` of a command's `_launch_argv`, with the index in it."""
    name = os.path.basename(words[0]) if words else ""
    if _LAUNCH_PYTHON.fullmatch(name):
        mode, k = _launch_python_argv(words, dirs)
        return k if mode == "script" else None
    if name == "source" or not name and len(words) > 1:
        return 1 if len(words) > 1 else None
    if name not in _SHELLS:
        return None
    k = 1
    while k < len(words):
        word = words[k]
        if word == "--":
            k += 1
            break
        if word[:1] not in ("-", "+") or word in ("-", "+"):
            break
        if not word.startswith("--") and ("c" in word[1:] or "s" in word[1:]):
            return None
        k += 2 if word in _LAUNCH_SHELL_VALUE_OPTIONS else 1
    return None if k >= len(words) or _launch_fd_word(words[k], dirs) else k


def _launch_unread_script(words, k, written):
    """Whether the script `words[k]` a command runs is one the policy cannot read even by
    name (#1203): a word the shell expands, or a file the line itself writes (`written`: the
    base names of the files the line writes, "*" when a written path is unread)."""
    return bool(_LAUNCH_UNREAD_WORD.search(words[k]) or "*" in written
                or os.path.basename(words[k]) in written)


def _launch_written_program(c, written):
    """Whether the command `c` runs, as its program word or through `uv run`, a file the
    line writes (review of PR #1212): a word whose base name is among `written` (the base
    names of `_launch_written_names`, "*" when a written path is unread), or, when one is
    unread, a program run by a path. The shell runs an executable file without a `#!` line
    as a shell script, so a script run by its own path is unread code as much as `sh x`."""
    words = list(c.words)
    if not words:
        return False
    if "*" in written:
        typed = _shell_words(c.raw)[:len(c.prefix) + 1]
        if any("/" in w for w in typed):
            return True
    # `uv run` takes options with values before its script or command: every later word
    # may be the file it runs.
    runs = words[2:] if tuple(words[:2]) == ("uv", "run") else words[:1]
    return any(os.path.basename(w) in written or "*" in written and "/" in w for w in runs)


def _launch_written_names(targets, commands):
    """The base names of the files a line writes (`_launch_unread_script`): its redirection
    targets ("*" for an unread one) and the destinations of its writing programs (#1203). An
    empty target is a substitution the parse left out (`> "$(mktemp)"`), so it is unread
    (review of PR #1212)."""
    written = {"*" if unread or not t else os.path.basename(t) for t, unread in targets}
    for c in commands:
        written.update(os.path.basename(w) for w in itertools.chain(
            _launch_git_dir_destinations(list(c.words))[0], _launch_write_destinations(c.words)))
    return written


def _launch_code_reads(command, commands, written=()):
    """Whether an interpreter on the line `command` that names the launcher reads code
    (`_launch_code_reader` says which command, for the reason)."""
    return _launch_code_reader(command, commands, written) is not None


def _launch_code_reader(command, commands, written=()):
    """What reads code on the line `command`, which names the launcher, as a deny reason
    names it (`_LAUNCH_UNREAD_CODE` with the program, `_LAUNCH_UNREAD_PROGRAM`), or None
    (#1861 AC5). An interpreter on the line that names the launcher reads code, not
    a script file: code given as a string, fed on standard input, or in a language whose
    one-liners run programs, may run the launcher with a subcommand it builds (#942). A
    program word the shell computes may be any of them.

    Code the policy cannot read counts too (#1203): a shell reading standard input or a
    string `_split` could not read (it reads a literal `-c` or `eval` string as commands),
    an `eval`, `source`, or `coproc` left among the words, and a script run by python or a
    shell that a variable names, that the line writes (`_launch_unread_script`), or that is
    given the launcher as an operand. A file the line writes is unread code too when the
    line runs it by its own path or through `uv run` (`_launch_written_program`, review of
    PR #1212). A script the line neither writes nor hands the launcher runs as it would on a
    line that does not name the launcher."""
    typed = _launch_typed_texts(command)
    dirs = _launch_fd_dirs(commands)
    for c in commands:
        words = c.words
        name = os.path.basename(words[0]) if words else ""
        if not name or (name not in ("[", "[[") and _LAUNCH_UNREAD_WORD.search(name)):
            return _LAUNCH_UNREAD_PROGRAM
        reader = _LAUNCH_UNREAD_CODE.format(name[:80])
        if name in ("eval", "source", "coproc"):
            return reader
        if _launch_written_program(c, written):
            return reader
        script = _launch_script_run(words, dirs)
        if script is not None:
            if not _launch_names(words[script]) and (
                    _launch_unread_script(words, script, written)
                    or any(_launch_names(w) or _LAUNCH_NAME.search(w)
                           for w in list(words)[script + 1:])):
                return reader
            continue
        if _launch_inert_interpreter(c, typed):
            continue
        if (_LAUNCH_PYTHON.fullmatch(name)
                and _launch_python_mode(words, dirs) in ("code", "stdin")):
            return reader
        if name in _SHELLS:
            return reader
        if name in _LAUNCH_CODE_PROGRAMS:
            return reader
    return None


# What an awk program may not hold to stay inert (#1161): a call that runs a command
# (`system`), a pipe to or from one, `getline`, a gawk directive (`@load`), or a `>` anywhere
# after a `print` or `printf`, whatever quotes, separators, or newlines stand between, since
# only those two redirect output (review of PR #1201). A comparison before every print is
# no write; a `>` the scan cannot place is taken as one.
_LAUNCH_AWK_RUNS = re.compile(r"system|getline|\||@|\bprintf?\b[\s\S]*>")

# One word of an inert awk as typed (second review of PR #1201): a whole single-quoted
# literal, or plain characters that the shell neither expands, globs, nor quotes, each
# ended by a blank or the end of the command. A `$`, backtick, quote of any other kind,
# backslash, brace, glob, tilde, redirection, or a quoted part joined to another part is
# no such word.
_LAUNCH_LITERAL_WORD = re.compile(r"[ \t]*(?:'([^']*)'|([A-Za-z0-9_./:,=+%@-]+))(?=[ \t]|\Z)")


def _launch_literal_words(raw):
    """The words of the simple command text `raw` as (text, single-quoted) pairs when every
    word is a `_LAUNCH_LITERAL_WORD`, else None: the shell runs exactly these words."""
    words, i = [], 0
    while raw[i:].strip(" \t"):
        match = _LAUNCH_LITERAL_WORD.match(raw, i)
        if not match:
            return None
        quoted = match.group(1) is not None
        words.append((match.group(1) if quoted else match.group(2), quoted))
        i = match.end()
    return words


def _launch_typed_texts(command):
    """The simple commands the line `command` types as its own segments (`_split`) whose
    output only the terminal or text programs read (second review of PR #1201): each is
    followed by the end of the line, a newline, `;`, `&&`, `||`, or `&`, or by a pipe (`|`,
    `|&`) into a command of literal words (`_launch_literal_words`) that only reads or prints
    text (`_launch_text_only`), and so on down the pipeline. A command a `-c` or `eval`
    string holds, or a heredoc feeds to a shell, is not among them: the shell expands that
    text before it reads the command again. Nor is a command or process substitution, or a
    command inside `( )` or `{ }`, whose output the line may run (`sh -c "$(...)"`,
    `source <(...)`, `xargs sh -c`), nor any segment when one cannot be found in the line as
    typed. A text typed twice counts only when every copy qualifies."""
    segments = _split(command, False, {}, {})[0]
    spans, start = [], 0
    for segment in segments:
        start = command.find(segment, start)
        if start < 0:
            return frozenset()
        spans.append((start, start + len(segment)))
        start += len(segment)

    def after(i):
        end = spans[i + 1][0] if i + 1 < len(spans) else len(command)
        return command[spans[i][1]:end].strip(" \t\n")

    typed, refused = set(), set()
    for i, segment in enumerate(segments):
        j = i
        while after(j) in ("|", "|&") and j + 1 < len(segments):
            j += 1
            words = _launch_literal_words(segments[j])
            if words is None or not _launch_text_only([text for text, _ in words]):
                break
        else:
            if after(j) in ("", ";", "&&", "||", "&"):
                typed.add(segment)
                continue
        refused.add(segment)
    return frozenset(typed - refused)


def _launch_inert_awk(c, words, typed):
    """Whether the awk `c` runs only a literal program that can start no role and write no
    file (second review of PR #1201): the line types it as a command (`typed`, see
    `_launch_typed_texts`), every typed word is literal and is the word the policy
    read (`_launch_literal_words`), the word at the program's position is one single-quoted
    literal that `_LAUNCH_AWK_RUNS` does not match, and no word starts with `-` but a leading
    `-F` separator, before the program or after it (`-f`, `--file`, `-i`, `--include`, `-l`,
    `--load`, `-E`, `--exec`, `-e`, `--source` load another program; an awk that permutes
    its options reads them after the program too). Anything else is not inert."""
    if c.raw not in typed:
        return False
    literal = _launch_literal_words(c.raw)
    if literal is None or [text for text, _ in literal] != words:
        return False
    k = 1
    if k < len(words) and words[k].startswith("-F"):
        k += 1 if len(words[k]) > 2 else 2
    if k >= len(words) or not literal[k][1]:
        return False
    if any(word.startswith("-") for word in words[k:]) or (k == 3 and words[2][:1] == "-"):
        return False
    return not _LAUNCH_AWK_RUNS.search(words[k])


def _launch_inert_interpreter(c, typed=frozenset()):
    """Whether an interpreter command runs only the literal code it is given, which can start
    no role and write no file (#1161), whatever the line names: a bare python with `-c` as
    its first option and code that holds no expansion and is inert
    (`_launch_inert_python`), or a bare awk, gawk, mawk, or nawk that the line types
    (`typed`, the line's `_launch_typed_texts`) and whose program word is one single-quoted
    literal (`_launch_inert_awk`). Neither has a prefix (`PYTHONSTARTUP=`, `env`), and a
    program named by a path may be any program. Its input, from a file or a pipe, is then
    data it reads and prints."""
    words = list(c.words)
    if (c.prefix or not words or c.requoted
            or _shell_words(c.raw)[:1] != [words[0]]):  # the words name /tmp/awk `awk`
        return False
    if _LAUNCH_PYTHON.fullmatch(words[0]):
        return (len(words) > 2 and words[1] == "-c" and not _LAUNCH_EXPANDS.search(words[2])
                and _launch_inert_python(words[2]))
    if words[0] not in ("awk", "gawk", "mawk", "nawk"):
        return False
    return _launch_inert_awk(c, words, typed)


def _launch_line_texts(command, commands, segments=None, substitutions=()):
    """The texts of a line whose redirections the shell applies (#942): each segment _split
    finds (a compound command's redirection included), each substitution, and the text of
    each command that holds a `>` among its words and was not typed as a segment (a `bash -c`
    string), never a heredoc body. A command whose text the policy requoted has no
    redirection, so its text is not read."""
    if segments is None:
        segments, substitutions = _split(command, False, {}, {})
    texts = list(itertools.chain(segments, substitutions))
    seen = set(texts)
    for c in commands:
        if c.requoted or not _any_word(c.words, _launch_redirect_word):
            continue
        raw = c.raw
        if raw not in seen:
            seen.add(raw)
            texts.append(raw)
    return texts


def _launch_redirect_word(words, i):
    """Whether a word holds a `>`, as a test for _any_word."""
    return ">" in words[i]


# A redirection operator at the start of a shape, longest first: an input (`<`, `<<`, `<<-`,
# `<<<`, `<&`), a read-write open (`<>`), or an output (`>`, `>>`, `>|`, `>&`).
_REDIRECT_OPERATOR = re.compile(r"<<<|<<-?|<>|<&?|>[>|]?&?")


def _launch_redirects(texts):
    """The output targets and input sources of the redirections in `texts`, as two lists of
    (word, unread) pairs (#942). A duplication (`2>&1`) or a device is no target, and text
    the policy cannot lex is one unread target.

    Every unquoted `<` or `>` of a word starts an operator (_REDIRECT_OPERATOR), read left to
    right as bash reads them, and its operand runs to the next one: `<x>out`, `0<x>out`,
    `<<EOF>out`, `<&0>out`, and `a<x>out` each write `out` (review of PR #1312). A `<>` is a
    target. The first source of a word also keeps the rest of the word, so a name an operand
    cut off is still read. A `<(` or a `<&` reads no file, and an operand left empty takes
    the next word. The operators are read in one pass, so the cost is linear in them.

    Each operand is sliced from the word at the indices of its aligned shape (_Shape), so a
    quote earlier in the word (`"a">out`, `''''>out`) moves no target (second review of PR
    #1312); a word whose shape is not one character per character of the word is one unread
    target."""
    targets, sources = [], []
    for text in texts:
        words = _lex(text)
        if words is None:
            targets.append(("", True))
            continue
        for k, (word, expands, shape, _) in enumerate(words):
            shape = getattr(shape, "aligned", shape)
            marks = [i for i, ch in enumerate(shape) if ch in "<>"]
            if marks and len(shape) != len(word):
                targets.append(("", True))
                continue
            # One pass over the marks, by index (third review of PR #1312): `j` only moves
            # forward, and the rest of the word is kept once, from the first input operator,
            # since it holds the rest of every later one.
            j, count, kept = 0, len(marks), False
            while j < count:
                operator = _REDIRECT_OPERATOR.match(shape, marks[j]).group()
                start = marks[j] + len(operator)
                while j < count and marks[j] < start:
                    j += 1
                end = marks[j] if j < count else None
                rest = word[start:end]
                unread = expands
                if not rest and end is None and k + 1 < len(words):
                    rest, unread = words[k + 1][0], words[k + 1][1]
                if operator == "<>" or operator.startswith(">"):
                    duplicate = operator.endswith("&")
                    if not (duplicate and re.fullmatch(r"\d*-?", rest)
                            or rest in _OUTPUT_DEVICES and not unread):
                        targets.append((rest, unread))
                elif operator != "<&" and not rest.startswith("("):
                    sources.append((rest, unread))
                    if end is not None and not kept:
                        sources.append((word[start:], unread))
                        kept = True
    return targets, sources


def _launch_writer(words):
    """Whether a command writes a file from its operands: a copy program, `git mv`, or a
    `sed` with a `w` command or `-i` (#942), or a text filter that writes a file
    (`_launch_filter_outputs`, #1203)."""
    name = os.path.basename(words[0]) if words else ""
    if name in _LAUNCH_COPY_PROGRAMS or tuple(words[:2]) == ("git", "mv"):
        return True
    if name in _LAUNCH_FILTER_WRITERS:
        return bool(_launch_filter_outputs(words))
    return name == "sed" and any(_LAUNCH_SED_WRITE.search(w) for w in words[1:])


def _launch_run_operand(words):
    """The index of the word a python command runs as its script or module, or None: that
    word runs the launcher, it is no source of a copy (#942)."""
    if not words or not _LAUNCH_PYTHON.fullmatch(os.path.basename(words[0])):
        return None
    mode = _launch_python_mode(words)
    if mode not in ("module", "script"):
        return None
    argv, at, _ = _launch_argv(words)
    for index, word in enumerate(argv[1:], 1):
        if mode == "module" and _LAUNCH_MODULE.fullmatch(word):
            return at[index]
        if mode == "script" and not word.startswith("-"):
            return at[index]
    return None


def _launch_grep_summary(words):
    """Whether a grep prints no line as it is: a count, file names, nothing, or a number
    before each line (`-c`, `-l`, `-L`, `-q`, `-n`, not undone by `--no-line-number`). An
    option the policy does not know may take the next word, so it reads as no summary
    (#942)."""
    found, k = set(), 1
    while k < len(words):
        word = words[k]
        if word == "--":
            break
        if word.startswith("--"):
            name = word.split("=", 1)[0]
            if "=" not in word and name not in _LAUNCH_GREP_FLAGS:
                return False
            found.add(name)
        elif word.startswith("-") and len(word) > 1:
            for i, flag in enumerate(word[1:], 1):
                if flag in _LAUNCH_GREP_ARGUMENT:
                    k += i == len(word) - 1
                    break
                found.add(flag)
        k += 1
    numbered = bool(found & _LAUNCH_GREP_NUMBERED) and "--no-line-number" not in found
    return numbered or bool(found & _LAUNCH_GREP_SUMMARY)


def _launch_no_content(c):
    """Whether a command prints no file's content (#942): a test (`[[ -f`), `wc`, a printer,
    `git diff`, `log`, `blame`, `status`, `shortlog`, or `ls-files` without an external diff
    or textconv, `gh pr diff`, or a grep that prints counts, names, or numbered lines. Each
    runs with no prefix and no word the shell expands, which could hold another option: a
    substitution reads as an empty word, a variable as an expanding one."""
    words = list(c.words)
    lexed = _lex(c.raw)
    if (c.prefix or not words or lexed is None or "" in words
            or any(expands or not word for word, expands, _, _ in lexed)):
        return False
    name = os.path.basename(words[0])
    if name in _LAUNCH_NO_CONTENT:
        return True
    if name in ("grep", "egrep", "fgrep"):
        return _launch_grep_summary(words)
    if name == "gh":
        return words[1:3] == ["pr", "diff"]
    if name != "git":
        return False
    k = 1
    while k < len(words) and words[k].startswith("-"):
        if words[k] == "-C":
            k += 2
        elif words[k] in _LAUNCH_GIT_QUIET_OPTIONS:
            k += 1
        else:
            return False
    return (k < len(words) and words[k] in _LAUNCH_NO_CONTENT_GIT
            and not any(_LAUNCH_GIT_RUN_OPTION.match(w) for w in words[k + 1:]))


def _launch_copies(commands, text_line, targets, sources):
    """Whether a line copies, links, or moves the launcher, judged by the source (#942).

    The line writes a file (a redirection, a copy program, `tee`, `dd`, `sed w`) and a
    command names the launcher among its operands: not the program it runs, not the script
    a python command runs, and not the words `echo` or `printf` print or a message carries,
    unless the line is no text line (a printer may feed `xargs cp` or a loop). An input
    redirection from the launcher (`done < agent_launch.py`) is a source too. A line whose
    every command prints no file content (`_launch_no_content`: a test, `wc`, `git diff`,
    `git log -p`, `gh pr diff`, `grep -n`) copies nothing, whatever it names."""
    if not (targets or any(_launch_writer(c.words) for c in commands)):
        return False
    if commands and all(_launch_no_content(c) for c in commands):
        return False
    if any(_launch_names(w) or _LAUNCH_NAME.search(w) for w, _ in sources):
        return True
    for c in commands:
        words = list(c.words)
        if text_line and (not words or words[0] in _LAUNCH_PRINTERS
                          or words[0] in _LAUNCH_TEXT_SUBCOMMANDS):
            continue
        # An inert sed's scripts are text, not files it reads, and an in-place one writes
        # each file back where it was, keeping no copy (#1204).
        skipped = {_launch_run_operand(words)}
        if _launch_inert_sed(words):
            if _launch_sed_in_place(words):
                continue
            skipped |= _launch_sed_scripts(words)
        if any(_launch_names(w) or _LAUNCH_NAME.search(w)
               for i, w in enumerate(words) if i and i not in skipped):
            return True
    return False


def _launch_reader(c):
    """Whether a command only reads: a text program, `gh`, or a git subcommand that reads,
    each run bare with no prefix (#942); a reserved word before it (`do`, `then`) changes no
    program (#1161)."""
    words = c.words
    if any(w not in _KEYWORDS for w in c.prefix) or not words:
        return False
    if words[0] == "git":
        # After a global option (`-c core.hooksPath=...`), `commit` runs the hooks it sets.
        k = 1
        while k < len(words) and words[k].startswith("-"):
            k += 2 if words[k] in ("-c", "-C") else 1
        readers = _LAUNCH_GIT_READERS if k == 1 else _LAUNCH_GIT_READERS - {"commit"}
        return k < len(words) and words[k] in readers
    if words[0] in _LAUNCH_FILTER_WRITERS and _launch_filter_outputs(words):
        return False  # `sort -o`, `uniq in out` (#1203)
    if words[0] == "find":
        return _launch_find_reader(c)
    if _launch_file_compiles(words):
        return False  # `file -C` writes a compiled magic file (#1892)
    return words[0] in _LAUNCH_READERS or _launch_text_only(words)


# The find tests that match a path pattern: one that names the git directory only excludes it
# when `-not` or `!` stands before the test or `-prune` follows its pattern (#1496).
_LAUNCH_FIND_PATH_TESTS = frozenset({
    "-path", "-ipath", "-wholename", "-iwholename", "-name", "-iname"})
_LAUNCH_FIND_NEGATIONS = frozenset({"-not", "!"})


def _launch_find_reader(c):
    """Whether a `find` only reads (#1496): the bare program as typed, its words the ones
    the line runs, none of them a word the shell expands or a glob it does not quote, no
    action that runs a program or writes a file (`_FIND_ACTIONS`, `-fprint`, `-fprint0`,
    `-fprintf`), and every word that names the git directory the pattern of a path test that
    excludes it (`-not -path "./.git/*"`, `-path ./.git -prune`). Any other find stays a
    command that may write, as before."""
    if c.requoted:
        return False
    lexed = _lex(c.raw)
    if not lexed or lexed[0] != ("find", False, "find", False):
        return False
    words = [text for text, _, _, _ in lexed]
    if words != list(c.words):
        return False
    for k, (text, expands, shape, _) in enumerate(lexed[1:], 1):
        if expands or _LAUNCH_GLOB_CHARS.search(shape):
            return False
        if text in _FIND_ACTIONS or text.startswith("-fprint"):
            return False
        if _launch_names_git_dir(text) and not (
                words[k - 1] in _LAUNCH_FIND_PATH_TESTS
                and (words[k - 2] in _LAUNCH_FIND_NEGATIONS or words[k + 1:k + 2] == ["-prune"])):
            return False
    return True


def _launch_names_git_dir(word):
    """Whether a word, in either form of `_launch_path_forms`, has a component that names the
    git directory (`_launch_glob_names`), or names a hook as `_LAUNCH_HOOKS_PATH` reads it."""
    return bool(_LAUNCH_HOOKS_PATH.search(word)) or any(
        _launch_glob_names(part, ".git")
        for form in _launch_path_forms(word) for part in _launch_path_parts(form, False))


def _launch_hook_writes(text, commands, targets, named=None):
    """Whether a line writes a git hook or moves the hooks (`core.hooksPath`) (#942): a
    redirection into a hooks directory, `hooksPath` written into a git configuration file,
    or a hooks path or the setting named on a line with a command that does not only read
    (`cp`, `chmod`, `git config`, `git -c`, a prefix such as `GIT_CONFIG_KEY_0=`). `named`,
    when given, is the text of a text line that is not data (see _launch_starts): only a
    hooks path or setting in it then counts for the last test (#1036)."""
    path, key = _LAUNCH_HOOKS_PATH.search(text), _LAUNCH_HOOKS_KEY.search(text)
    if not (path or key):
        return False
    if any(_LAUNCH_HOOKS_PATH.search(form)
           for t, _ in targets for form in _launch_path_forms(t)):
        return True
    if key and any(unread or _launch_config_file(t) for t, unread in targets):
        return True
    if named is not None:
        path, key = _LAUNCH_HOOKS_PATH.search(named), _LAUNCH_HOOKS_KEY.search(named)
        if not (path or key):
            return False
    return not all(_launch_reader(c) or (not path and _launch_key_read(c)) for c in commands)


def _launch_key_read(c):
    """Whether a command names the hooks key only to read it (#942): `git config` with a read
    action and no edit (`--get core.hooksPath`), or a unittest or pytest run whose every word
    holding the key is a `-k` filter."""
    words = list(c.words)
    if c.prefix or not words:
        return False
    if words[:2] == ["git", "config"]:
        rest = set(words[2:])
        return bool(rest & _LAUNCH_CONFIG_READS) and not rest & _LAUNCH_CONFIG_EDITS
    modules = (["unittest"], ["pytest"])
    runs_tests = (os.path.basename(words[0]) in ("pytest", "py.test")
                  or (_LAUNCH_PYTHON.fullmatch(os.path.basename(words[0])) is not None
                      and any(words[k] == "-m" and words[k + 1:k + 2] in modules
                              for k in range(1, len(words)))))
    if not runs_tests:
        return False
    for k, word in enumerate(words):
        if _LAUNCH_HOOKS_KEY.search(word) and not (k and words[k - 1] == "-k"):
            return False
    return True


def _launch_path_parts(word, substituted):
    """The components of a path word, without empty and `.` ones; a word that starts with `/`
    on a line with a substitution may start with that substitution's output, which the policy
    cannot read, so it gets a leading `$` component (#942)."""
    parts = [p for p in word.split("/") if p not in ("", ".")]
    return ["$"] + parts if substituted and word.startswith("/") else parts


def _launch_git_hook_path(word, substituted, after_cd):
    """Whether a path word may name a git hook through an expansion (#942): a component that
    matches `.git` followed by `hooks`, by a glob, or by a word the shell expands
    (`.git/ho*`, `.git/$d`, `.git/*/x`); a glob that matches `.git` followed by anything
    (`.gi?/hooks`); a component the shell expands followed by one that matches `hooks`
    (`$GIT_DIR/ho*`); or, after a `cd` into the git directory or into an unread path, a
    relative path that starts with `hooks`. Each form of `_launch_path_forms` is tested
    (`.git/x/../hooks/y`, second review of PR #1101)."""
    return any(_launch_git_hook_form(form, substituted, after_cd)
               for form in _launch_path_forms(word))


def _launch_git_hook_form(word, substituted, after_cd):
    """`_launch_git_hook_path` for one form of a path word."""
    parts = _launch_path_parts(word, substituted)
    for i, part in enumerate(parts):
        rest = parts[i + 1:]
        if _launch_glob_names(part, ".git"):
            if rest and (_LAUNCH_GLOB_CHARS.search(part)
                         or _launch_glob_names(rest[0], "hooks")
                         or any(_LAUNCH_GLOB_CHARS.search(p) or _LAUNCH_EXPANDS.search(p)
                                for p in rest)):
                return True
        elif _LAUNCH_EXPANDS.search(part) and rest and _launch_glob_names(rest[0], "hooks"):
            return True
    return (after_cd and not word.startswith("/") and bool(parts)
            and _launch_glob_names(parts[0], "hooks"))


def _launch_cd_into_git(word, substituted):
    """Whether a `cd` target is in the git directory (a component that matches `.git`) or is
    a path the policy cannot read (a variable, a substitution) (#942)."""
    parts = _launch_path_parts(word, substituted)
    return (not word or any(_launch_glob_names(p, ".git") or _LAUNCH_EXPANDS.search(p)
                            for p in parts))


def _launch_expanded_hook_writes(commands, targets, substituted):
    """Whether a line writes a git hook through a path the shell expands (#942): a redirection
    into such a path (`_launch_git_hook_path`), such a path named by a command that does not
    only read or change directory, or a `cd` into the git directory followed by a command
    that does not only read. The literal `.git/hooks` spelling is `_launch_hook_writes`."""
    cds = [w for c in commands if c.words and c.words[0] in _LAUNCH_NAVIGATION
           for w in c.words[1:2]]
    into_git = [w for w in cds if _launch_cd_into_git(w, substituted)]
    if any(_launch_git_hook_path(t, substituted or unread, bool(into_git))
           for t, unread in targets):
        return True
    # A `for` header assigns its words to a variable and writes nothing (#1161).
    writers = [c for c in commands
               if c.words and c.words[0] not in _LAUNCH_NAVIGATION and not _launch_reader(c)
               and not (c.words[0] == "for" and c.words[2:3] == ["in"] and not c.prefix)]
    if not writers:
        return False
    if any(_launch_glob_names(p, ".git")
           for w in into_git for p in _launch_path_parts(w, substituted)):
        return True
    test = _launch_hook_path_word(substituted, bool(into_git))
    return any(_any_word(_launch_path_words(c), test) for c in commands)


def _launch_path_words(command):
    """The words after a command's program that may name a path: all of them, but for a sed
    the scripts that run and name nothing (`_launch_sed_inert`), which are no path
    (`463s/.*/x/` is no `.g*/x`, #1036). Any other script stays, with each of its words, an
    escaped `/` read as a `/`: a command of it may run, read, or write one (`1e cp a
    .gi?/hooks/x`, `1,5w .g*/hooks/x`; review of PR #1101).

    The sed is a bare `sed` as typed, with no prefix: one named by a path (`/tmp/bin/sed`) or
    found through an assignment or a wrapper (`PATH=/tmp/bin sed`, `env sed`) may be any
    program, which reads no script, so every word of it stays (second review of PR #1101).
    `words` holds the program's name, so the test reads `raw`; a requoted `raw` is not the
    text as typed and keeps every word too."""
    words = command.words
    if (not words or words[0] != "sed" or command.prefix or command.requoted
            or _shell_words(command.raw)[:1] != ["sed"]):
        return words[1:]
    scripts = _launch_sed_scripts(list(words))
    kept = []
    for k, word in enumerate(words):
        if not k or k in scripts and _launch_sed_inert(word.removeprefix("--expression=")):
            continue
        kept.append(word)
        if k in scripts:
            kept += [piece.replace("\\/", "/") for piece in re.split(r"[\s;]+", word) if piece]
    return kept


# One command of a sed script that runs, reads, and writes nothing (review of PR #1101): an
# optional address or range of line numbers, `$`, or `/regex/`, with an optional `!`, then
# `d`, `p`, or the start of an `s` command, whose delimiter is a punctuation character.
_LAUNCH_SED_ADDRESS = r"(?:\d+(?:~\d+)?|\$|/(?:\\.|[^/\\\n])*/[IM]*)"
_LAUNCH_SED_INERT_HEAD = re.compile(
    rf"\s*(?:{_LAUNCH_SED_ADDRESS}(?:\s*,\s*(?:{_LAUNCH_SED_ADDRESS}|[+~]\d+))?\s*!?\s*)?"
    r"(?:[dp]|s(?P<delimiter>[!-/:-@\[\]-`{-~]))")
_LAUNCH_SED_INERT_FLAGS = re.compile(r"[gpiImM0-9]*")
_LAUNCH_SED_INERT_END = re.compile(r"[ \t]*(?:[;\n]|\Z)")


def _launch_sed_brackets_read(text, delimiter):
    """Whether GNU and BSD sed end the regular expression `text` at the same delimiter
    (#1892, review of PR #1891). `text` is the expression as GNU sed reads it: up to the
    first `delimiter` no backslash escapes, a bracket expression or not. BSD sed reads a
    delimiter inside a bracket expression as text, so in `s,[,],;s,w f,,` it reads one `s`
    command with a `w` flag where GNU sed reads two `s` commands. The two agree when each
    bracket expression of `text`, read as POSIX does (an optional `^`, a `]` first as
    text, the classes `[:x:]`, `[.x.]` and `[=x=]`, a backslash as text), closes inside
    `text` and holds no `delimiter`."""
    k = 0
    while k < len(text):
        if text[k] == "\\":
            k += 2
            continue
        if text[k] != "[":
            k += 1
            continue
        j = k + 1
        if text[j:j + 1] == "^":
            j += 1
        if text[j:j + 1] == "]":
            j += 1
        while text[j:j + 1] != "]":
            if j >= len(text):
                return False
            if text[j] == "[" and text[j + 1:j + 2] in (".", ":", "="):
                end = text.find(text[j + 1] + "]", j + 2)
                if end < 0:
                    return False
                j = end + 2
            else:
                j += 1
        if delimiter in text[k:j + 1]:
            return False
        k = j + 1
    return True


def _launch_sed_inert(script):
    """Whether a sed script runs, reads, and writes nothing, so its text names no path
    (review of PR #1101): one or more `s` commands with flags from `gpiImM` and digits, `d`,
    or `p`, each after an optional plain address and separated by `;` or a newline. Any
    other command (`e`, `r`, `R`, `w`, `W`, `a`, a block) or flag (`e`, `w`) keeps it out;
    an escaped newline in an `s` command does too, and so does a bracket expression that
    GNU and BSD sed end at different places (`_launch_sed_brackets_read`, #1892): the
    script is read here as GNU sed reads it, and BSD sed may read a `w` in it."""
    k = 0
    while True:
        head = _LAUNCH_SED_INERT_HEAD.match(script, k)
        if not head:
            return False
        k = head.end()
        delimiter = head.group("delimiter")
        # The address or range before the command, whose delimiter is `/`.
        if not _launch_sed_brackets_read(head.group(0)[:-2 if delimiter else -1], "/"):
            return False
        if delimiter:
            part = re.compile(r"(?:\\.|[^\\\n%s])*%s" % (re.escape(delimiter),
                                                       re.escape(delimiter)))
            for index in range(2):
                match = part.match(script, k)
                if not match:
                    return False
                if index == 0 and not _launch_sed_brackets_read(match.group(0)[:-1],
                                                                delimiter):
                    return False
                k = match.end()
            k = _LAUNCH_SED_INERT_FLAGS.match(script, k).end()
        end = _LAUNCH_SED_INERT_END.match(script, k)
        if not end:
            return False
        k = end.end()
        if k >= len(script.rstrip()):
            return True


def _launch_sed_scripts(words):
    """The indexes of the words a sed reads as its scripts (#1036): the value of each `-e` or
    `--expression`, or, with neither and no `-f`, the first operand. A cluster of short
    options the policy does not read (`-ne`) gives none."""
    scripts, given, k = set(), False, 1
    while k < len(words):
        word = words[k]
        if word == "--":
            k += 1
            break
        if word in ("-e", "--expression"):
            scripts.add(k + 1)
            given, k = True, k + 2
            continue
        if word in ("-f", "--file", "-l", "--line-length"):
            given, k = given or word in ("-f", "--file"), k + 2
            continue
        if word.startswith("--expression="):
            scripts.add(k)
            given = True
        elif word.startswith("--file="):
            given = True
        elif word.startswith("-i") or word.startswith("--"):
            pass
        elif word.startswith("-") and len(word) > 1:
            if not set(word[1:]) <= set("nEruszi"):
                return set()
        else:
            break
        k += 1
    if not given and k < len(words):
        scripts.add(k)
    return scripts


@functools.lru_cache(maxsize=None)
def _launch_hook_path_word(substituted, after_cd):
    """_launch_git_hook_path of one word, as a test for _any_word: one function for each pair
    of flags, so the answers a _Words view keeps are shared by every command of a chain."""
    def test(words, i):
        return _launch_git_hook_path(words[i], substituted, after_cd)
    return test


# Text filters that write files of their own (#1203): `sort -o`, the output operand of `uniq`,
# and the pieces `split` and `csplit` write under a prefix (`x` and `xx` when none is given).
# The short options of `sort` that take a value, which ends the option word.
_LAUNCH_FILTER_WRITERS = frozenset({"sort", "uniq", "split", "csplit"})
_LAUNCH_SORT_VALUE_FLAGS = frozenset("kotST")


def _launch_long_option(word, option):
    """The value of `word` when it is the long option `option` or a prefix getopt accepts for
    it (`--out=f` for `--output`): the text after `=`, "" when the value is the next word, or
    None when `word` is another word (#1203)."""
    name, equals, value = word.partition("=")
    if len(name) < 3 or not option.startswith(name):
        return None
    return value if equals else ""


def _launch_filter_outputs(words):
    """The files a `sort`, `uniq`, `split`, or `csplit` writes (#1203): the value of every
    `sort -o` or `--output` (`-uo f`, `-of`, `--out=f`), every `uniq` operand after its first
    (an option value the policy reads as an operand counts too), every `split` operand after
    its first and the default prefix `x`, and every `csplit -f` or `--prefix` with the default
    prefix `xx`. Each word may be the file, so no write hides behind an option's value."""
    name = os.path.basename(words[0]) if words else ""
    if name not in _LAUNCH_FILTER_WRITERS:
        return []
    operands = _launch_operands(list(words))
    found, plain, k = [], [], 0
    while k < len(operands):
        word = operands[k]
        if word == "--":
            plain += operands[k + 1:]
            break
        nxt = operands[k + 1] if k + 1 < len(operands) else None
        long = _launch_long_option(word, {"sort": "--output", "csplit": "--prefix"}.get(
            name, "--")) if word.startswith("--") else None
        if long is not None:
            if long == "" and nxt is not None:
                found.append(nxt)
                k += 1
            elif long:
                found.append(long)
        elif name == "sort" and word.startswith("-") and not word.startswith("--"):
            for i, flag in enumerate(word[1:], 2):
                if flag in _LAUNCH_SORT_VALUE_FLAGS:
                    value = word[i:] or nxt
                    if flag == "o" and value is not None:
                        found.append(value)
                    k += not word[i:]
                    break
        elif name == "csplit" and word.startswith("-f") and not word.startswith("--"):
            if word[2:]:
                found.append(word[2:])
            elif nxt is not None:
                found.append(nxt)
                k += 1
        elif not word.startswith("-") or word == "-":
            plain.append(word)
        k += 1
    if name in ("uniq", "split"):
        found += plain[1:]
    return found + {"split": ["x"], "csplit": ["xx"]}.get(name, [])


def _launch_write_destinations(words):
    """The files a command writes from its operands (#942): every operand of `tee`, `sponge`,
    `chmod`, `touch`, `truncate`, and an in-place `sed`; the `of=` of `dd`; the last
    operand, or the `-t` directory, of a copy program or `git mv`; and the files a text
    filter writes (`_launch_filter_outputs`, #1203)."""
    if not words:
        return []
    name = os.path.basename(words[0])
    if name in _LAUNCH_FILTER_WRITERS:
        return _launch_filter_outputs(words)
    start = 2 if tuple(words[:2]) == ("git", "mv") else 1
    if not (name in ("tee", "sponge", "chmod", "touch", "truncate", "dd", "sed")
            or name in _LAUNCH_COPY_PROGRAMS or start == 2):
        return []
    words = list(words)
    operands, target, k = [], None, start
    while k < len(words):
        word = words[k]
        if word == "--":
            operands += words[k + 1:]
            break
        if word in ("-t", "--target-directory") and k + 1 < len(words):
            target, k = words[k + 1], k + 2
            continue
        if word.startswith("--target-directory="):
            target = word.split("=", 1)[1]
        elif not word.startswith("-") or word == "-":
            operands.append(word)
        k += 1
    if name in ("tee", "sponge", "chmod", "touch", "truncate"):
        return operands
    if name == "dd":
        return [w[3:] for w in words[1:] if w.startswith("of=")]
    if name == "sed":
        return operands if any(_LAUNCH_SED_WRITE.search(w) for w in words[1:]) else []
    if name in _LAUNCH_COPY_PROGRAMS or start == 2:
        return [target] if target is not None else operands[-1:]
    return []


def _launch_config_target(word, unread):
    """Whether a written path is a git or gh configuration file (`_LAUNCH_CONFIG_FILE`), a
    glob that matches one (`.git/con*` is `_launch_git_hook_path`; `~/.gitcon*` here), or an
    unread path that names a git configuration variable (`$GIT_CONFIG_GLOBAL`) (#942)."""
    if _launch_config_file(word):
        return True
    if unread and re.search(r"GIT_CONFIG|XDG_CONFIG", word):
        return True
    return any(_launch_glob_names(os.path.basename(form), name)
               for form in _launch_path_forms(word) for name in (".gitconfig", "gitconfig"))


def _launch_config_writes(command, commands, targets):
    """Whether a line writes a git configuration file with content the policy cannot read as
    plain text free of a key that runs a program (#942): a copy into one (`cp /tmp/c
    .git/config`), or a redirection into one from a line that is not only `echo`, `printf`,
    or `cat` fed by a heredoc, whose text holds an escape, a format, a variable, a brace, or
    a glob (`printf "hooks\\x50ath"`), or names such a key (`_LAUNCH_CONFIG_RISKY`).

    A relative path counts as written in each directory a `cd` or `pushd` of the line, or a
    prefix's `-C`, names (`cd ~/.config/git; cat /tmp/c > config`) (#1203)."""
    dirs = [""] + [d.rstrip("/") + "/" for c in commands for d in (
        _launch_operands(list(c.words))[-1:] if c.words and c.words[0] in ("cd", "pushd")
        else []) + _launch_chdirs(c.prefix)]

    def config_target(word, unread):
        return any(_launch_config_target(d + word if d and not word.startswith(("/", "~"))
                                         else word, unread) for d in dirs)

    for c in commands:
        for word in _launch_write_destinations(c.words):
            if config_target(word, bool(_LAUNCH_EXPANDS.search(word))):
                return True
    if not any(config_target(t, unread) for t, unread in targets):
        return False
    text = "\n".join(itertools.chain((command,), (_launch_text(c.words) for c in commands)))
    plain = all(not c.prefix and c.words
                and os.path.basename(c.words[0]) in _LAUNCH_CONFIG_PRINTERS
                and not (c.words[0] == "cat" and _launch_cat_reads_file(list(c.words)))
                for c in commands)
    return not plain or bool(_LAUNCH_CONFIG_UNREAD.search(command)
                             or _LAUNCH_CONFIG_RISKY.search(text))


def _launch_cat_reads_file(words):
    """Whether a `cat` names a file to read among its words, beside its redirections and the
    word each bare redirection operator takes (#942): its output is then that file's content."""
    k = 1
    while k < len(words):
        word = words[k]
        if re.fullmatch(r"\d*(?:[<>]+|&>>?|>\||<<-?|<<<)", word):
            k += 2
            continue
        if not word.startswith("-") and not re.match(r"\d*[<>&]", word):
            return True
        k += 1
    return False


# The git directory named on a line: a `.git` component, the git rev-parse options that print
# it or a path in it, the variables that name it, or a `hooks` component. A destination the
# shell expands on such a line may be in the git directory (#942, review of PR #986).
_LAUNCH_GIT_DIR_MENTION = re.compile(
    r"(?<![\w-])\.git(?![\w-])|--(?:absolute-)?git-(?:common-)?dir\b|--git-path\b"
    r"|\bGIT_(?:COMMON_)?DIR\b|(?<![\w.-])hooks(?![\w.-])", re.IGNORECASE)
# The git directory named in code an interpreter is given: no `hooks`, which settings name.
_LAUNCH_GIT_DIR_CODE = re.compile(
    r"(?<![\w-])\.git(?![\w-])|--(?:absolute-)?git-(?:common-)?dir\b|--git-path\b"
    r"|\bGIT_(?:COMMON_)?DIR\b", re.IGNORECASE)
# Programs whose output names no path the line does not already spell (`_launch_place`): a
# substitution made only of them cannot build `.git` from pieces (`$(echo .gi)t`), so a
# destination built from it is read as a path outside the git directory unless the line names
# the git directory. The git subcommands print a commit, a ref, or tracked paths, never `.git`.
_LAUNCH_PLACE_PROGRAMS = frozenset({
    "mktemp", "pwd", "date", "whoami", "id", "hostname", "uname", "nproc", "dirname",
    "basename", "realpath", "readlink", "getconf"})
_LAUNCH_PLACE_GIT = frozenset({"rev-parse", "ls-files", "merge-base", "symbolic-ref"})
# Prefix options that run the command in another directory: `env -C`, `sudo -D`; the
# assignment that makes git check files out into another work tree; and the builtins that
# print nothing a substitution could use to build a path.
_LAUNCH_CHDIR_OPTIONS = ("-C", "-D", "--chdir")
_LAUNCH_WORK_TREE = "GIT_WORK_TREE="
_LAUNCH_QUIET_BUILTINS = frozenset({
    "cd", "pushd", "popd", "for", "read", "mapfile", "readarray", "export", "declare",
    "typeset", "local", "readonly", "true", "false", ":", "test", "[", "[[", "shopt", "set",
    "unset", "exit", "return", "wait", "sleep"})
# A redirection operator as its own word, or glued to its target, among a command's words.
_LAUNCH_REDIRECT_WORD = re.compile(r"\d*(?:[<>]+[|&]?|&>>?|<<-?|<<<)")
_LAUNCH_REDIRECT_GLUED = re.compile(r"\d*(?:<|>|&>)")
# A shell expansion in a word: the substitution mark (`_SUBSTITUTED`, first, so a letter glued
# to it is not read as part of a name), a simple or braced variable, a backtick.
_LAUNCH_VARIABLE = re.compile(
    r"\$__policy_substitution__|\$(?:\{([^}]*)\}|([A-Za-z_]\w*)|[0-9@*#?$!-])|`")
_LAUNCH_ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)(?:\[[^\]]*\])?\+?=(.*)", re.DOTALL)
# An assignment that appends to the variable's value (`D+=t`).
_LAUNCH_APPEND = re.compile(r"[A-Za-z_]\w*(?:\[[^\]]*\])?\+=")
_LAUNCH_DECLARATIONS = frozenset({"export", "declare", "typeset", "local", "readonly"})
# Programs that write the files their operands name, those that link or bind their sources,
# and those that write into a directory an option names, or into the current one (#942).
_LAUNCH_OPERAND_WRITERS = frozenset({
    "tee", "sponge", "touch", "truncate", "chmod", "chown", "chgrp", "rename", "gzip", "gunzip",
    "bzip2", "bunzip2", "xz", "unxz", "zstd", "unzstd", "lz4", "uncompress"})
_LAUNCH_TARGET_WRITERS = frozenset({
    "cp", "mv", "ln", "link", "install", "rsync", "scp", "ditto", "mount", "bindfs"})
_LAUNCH_LINKERS = frozenset({"ln", "link", "bindfs"})
_LAUNCH_BINDS = frozenset({"--bind", "--rbind", "-B", "-R"})


# A redirection operator at the start of a word: its target is the rest of the word.
_LAUNCH_REDIRECT_OPERATOR = re.compile(r"\d*(?:&>>?|<<<|<<-?|<>|[<>]&|>>|>\||<|>)")


def _launch_argv(words):
    """A simple command's program and arguments, apart from its redirections (second review
    of PR #1212): `(argv, at, redirections)`, where `at` holds the index in `words` of each
    word of `argv` and `redirections` each `(operator, target)` pair. An operator alone in
    its word (`<`, `0<`, `<>`, `<<<`, `>`, `2>>`, `&>`, `>|`, `<&`) takes the next word as
    its target; one glued to its target (`0</tmp/x`, `2>/dev/null`, `<&3`, `<<EOF`) holds
    it. The expanded-heredoc mark is dropped, and the program word is always kept. Every
    lookup of the script a launch or git-directory rule judges reads `argv`, so no
    redirection, wherever it sits, is ever read as a script or an option."""
    words = list(words)
    if not words:
        return [], [], []
    argv, at, redirections, k = [words[0]], [0], [], 1
    while k < len(words):
        word = words[k]
        if word == _EXPANDED_HEREDOC:
            pass
        elif _LAUNCH_REDIRECT_WORD.fullmatch(word):
            redirections.append((word, words[k + 1] if k + 1 < len(words) else ""))
            k += 1
        elif _LAUNCH_REDIRECT_GLUED.match(word):
            operator = _LAUNCH_REDIRECT_OPERATOR.match(word).group()
            redirections.append((operator, word[len(operator):]))
        else:
            argv.append(word)
            at.append(k)
        k += 1
    return argv, at, redirections


def _launch_operands(words):
    """A command's words after its program, without its redirections, the word a bare
    redirection operator takes, and the expanded-heredoc mark (#942): its `_launch_argv`
    after the program."""
    return _launch_argv(words)[0][1:]


class _LaunchOperands:
    """_launch_operands of a command's words, read only as far as a check asks (#942): a git
    command is judged by its options and subcommand, so a chain of `git bisect run` reads no
    words past them for each command of the chain. `at` holds the index in `words` of each
    operand found."""

    __slots__ = ("words", "found", "at", "k")

    def __init__(self, words):
        self.words, self.found, self.at, self.k = words, [], [], 1

    def has(self, i):
        """Whether there is an operand at index i, reading the words up to it."""
        words, found = self.words, self.found
        while len(found) <= i and self.k < len(words):
            word = words[self.k]
            if word == _EXPANDED_HEREDOC:
                pass
            elif _LAUNCH_REDIRECT_WORD.fullmatch(word):
                self.k += 1
            elif not _LAUNCH_REDIRECT_GLUED.match(word):
                found.append(word)
                self.at.append(self.k)
            self.k += 1
        return i < len(found)

    def __getitem__(self, i):
        if not self.has(i):
            raise IndexError(i)
        return self.found[i]

    def all(self):
        """Every operand, as _launch_operands returns them."""
        self.has(len(self.words))
        return self.found


def _launch_option_values(operands, short, long):
    """The values of an option given as `-C dir`, `-Cdir`, `--directory dir`, or
    `--directory=dir`, and the operands left once options are removed (#942)."""
    values, rest, k = [], [], 0
    while k < len(operands):
        word = operands[k]
        if word in short + long:
            if k + 1 < len(operands):
                values.append(operands[k + 1])
            k += 2
            continue
        glued = next((word[len(o):] for o in short if word.startswith(o) and len(word) > 2),
                     None)
        if glued is None:
            glued = next((word.split("=", 1)[1] for o in long if word.startswith(o + "=")), None)
        if glued is not None:
            values.append(glued)
        elif word == "--":
            rest += operands[k + 1:]
            break
        elif not word.startswith("-") or word == "-":
            rest.append(word)
        k += 1
    return values, rest


def _launch_tar_writes(name, operands):
    """The directories an archive program extracts into, or the archive it creates (#942):
    `tar -x` writes into its `-C` directory or the current one, `tar -c` writes its `-f`
    file, `unzip` its `-d` directory or the current one, `cpio -i` and `pax -r` the current
    one, `7z x` its `-o` directory or the current one."""
    if name in ("tar", "bsdtar", "gtar"):
        flags = "".join(w.lstrip("-") for w in operands[:1] if not w.startswith("--"))
        flags += "".join(w[1:] for w in operands[1:] if re.fullmatch(r"-[A-Za-z]+", w))
        extract = "x" in flags or any(w in ("--extract", "--get") for w in operands)
        if extract:
            dirs, _ = _launch_option_values(operands, ("-C",), ("--directory",))
            return dirs or ["."]
        files = [operands[k + 1] for k, w in enumerate(operands[:-1])
                 if w == "--file" or re.fullmatch(r"-?[A-Za-z]*f", w)]
        return files + [w.split("=", 1)[1] for w in operands if w.startswith("--file=")]
    if name == "unzip":
        dirs, _ = _launch_option_values(operands, ("-d",), ())
        return dirs or ["."]
    if name in ("cpio", "pax"):
        dirs, rest = _launch_option_values(operands, ("-D",), ("--directory",))
        if any(re.fullmatch(r"-[A-Za-z]*p[A-Za-z]*", w) for w in operands):
            return dirs + rest[-1:]
        return dirs or ["."]
    if name in ("7z", "7za", "7zr") and operands[:1] in (["x"], ["e"]):
        return [w[2:] for w in operands if w.startswith("-o")] or ["."]
    return []


_LAUNCH_GIT_WRITE_SUBCOMMANDS = frozenset({
    "mv", "apply", "checkout-index", "archive", "format-patch", "diff", "log", "show",
    "worktree", "bundle", "clone", "init", "submodule"})


def _launch_git_writes(operands):
    """The paths a git command writes files into outside git's own bookkeeping (#942): the
    `--work-tree` it checks files out into, the path `git worktree add`, `clone`, `init` or
    `submodule add` creates, the `--prefix` of `checkout-index`, the `--directory` of
    `apply`, the destination of `mv`, and the output file or directory of `archive`,
    `bundle create`, `format-patch`, `diff`, `log`, and `show`. The git directory a
    subcommand updates itself (`commit`, `fetch`, `add`) is not one of them. `operands` is a
    _LaunchOperands, read past the subcommand only for a subcommand that writes a path."""
    found, k = [], 0
    while operands.has(k) and operands[k].startswith("-"):
        word = operands[k]
        if word == "--work-tree" and operands.has(k + 1):
            found.append(operands[k + 1])
        elif word.startswith("--work-tree="):
            found.append(word.split("=", 1)[1])
        k += 2 if word in _GIT_GLOBAL_VALUE_OPTIONS else 1
    sub = operands[k] if operands.has(k) else ""
    if sub not in _LAUNCH_GIT_WRITE_SUBCOMMANDS:
        return found
    rest = operands.all()[k + 1:]
    if sub == "mv":
        dirs, files = _launch_option_values(rest, ("-t",), ("--target-directory",))
        return found + dirs + files[-1:]
    if sub == "apply":
        return found + _launch_option_values(rest, (), ("--directory",))[0]
    if sub == "checkout-index":
        return found + _launch_option_values(rest, (), ("--prefix",))[0]
    if sub in ("archive", "format-patch", "diff", "log", "show"):
        return found + _launch_option_values(
            rest, ("-o",), ("--output", "--output-directory"))[0]
    if sub == "worktree" and rest[:1] == ["add"]:
        return found + _launch_option_values(rest[1:], ("-b", "-B"), ("--reason",))[1][:1]
    if sub == "bundle" and rest[:1] == ["create"]:
        return found + _launch_option_values(rest[1:], (), ())[1][:1]
    if sub in ("clone", "init") or sub == "submodule" and rest[:1] == ["add"]:
        values, plain = _launch_option_values(
            rest, ("-b", "-o", "-c", "-u"), ("--separate-git-dir", "--template", "--reference",
                                             "--branch", "--origin", "--config", "--depth"))
        if sub == "init":
            return found + plain[:1] + [v for v in values if v]
        return found + plain[-1:] if len(plain) > 1 else found
    return found


# A `git init` reinitializing an existing repository copies its template directory into that
# repository's git directory ("Running git init in an existing repository is safe ... The
# primary reason for rerunning git init is to pick up newly added templates", git-init(1),
# DESCRIPTION and TEMPLATE DIRECTORY), and `--separate-git-dir` moves it (#942, review of PR
# #986). The template comes from `--template`, `GIT_TEMPLATE_DIR`, or `init.templateDir`.
_LAUNCH_GIT_INIT = frozenset({"init", "init-db"})
_LAUNCH_GIT_INIT_LINE = re.compile(
    r"GIT_TEMPLATE_DIR|GIT_CONFIG_(?:COUNT|PARAMETERS|GLOBAL|SYSTEM|KEY)|init\.templatedir",
    re.IGNORECASE)
_LAUNCH_GIT_INIT_ALIAS = re.compile(r"alias\.[^=]*=.*\binit\b", re.IGNORECASE | re.DOTALL)
_LAUNCH_GIT_INIT_DIR = re.compile(r"(?<![\w$])GIT_DIR=(\S*)")
_LAUNCH_LITERAL_PATH = re.compile(r"[^$`*?\[\]{}~\\]+")


def _launch_new_tmp_path(path):
    """Whether a path is a literal path under /tmp with no `..` and no `.git` component, so a
    `git init` there reinitializes no checkout the agent works in (#942)."""
    parts = path.split("/")
    return (bool(_LAUNCH_LITERAL_PATH.fullmatch(path)) and path.startswith("/tmp/")
            and ".." not in parts and ".git" not in (p.lower() for p in parts)
            and len(os.path.normpath(path)) > len("/tmp/"))


def _launch_git_init_writes(c, command):
    """Whether a command is a `git init` that may write into an existing git directory (#942,
    review of PR #986): any `git init` that names a template (`--template`, `-c` or
    `--config-env` with `init.templateDir`, `GIT_TEMPLATE_DIR` or a `GIT_CONFIG_*` variable on
    the line) or `--separate-git-dir`, and any whose directory (its operand after each `-C`)
    or git directory (`--git-dir`, `GIT_DIR`) is not a literal new path under /tmp. A program
    the shell computes, given `init`, and a `-c alias.<name>=init` count as `git init`."""
    words = c.words
    if not words:
        return False
    name = os.path.basename(words[0])
    if not name or _LAUNCH_VARIABLE.search(words[0]):
        return any(w in _LAUNCH_GIT_INIT for w in _launch_operands(words))
    if name != "git":
        return False
    operands = _LaunchOperands(words)
    places, git_dirs, configs, k = [], [], [], 0
    while operands.has(k) and operands[k].startswith("-"):
        word = operands[k]
        value = operands[k + 1] if operands.has(k + 1) else ""
        if word == "-C":
            places.append(value)
        elif word == "--git-dir":
            git_dirs.append(value)
        elif word.startswith("--git-dir="):
            git_dirs.append(word.split("=", 1)[1])
        elif word in ("-c", "--config-env"):
            configs.append(value)
        elif word.startswith("--config-env="):
            configs.append(word.split("=", 1)[1])
        k += 2 if word in _GIT_GLOBAL_VALUE_OPTIONS else 1
    if any(_LAUNCH_GIT_INIT_ALIAS.search(v) for v in configs):
        return True
    if not operands.has(k) or operands[k] not in _LAUNCH_GIT_INIT:
        return False
    rest = operands.all()[k + 1:]
    # git accepts any unique prefix of a long option (`--templ=`, `--sep`).
    named = [w[2:].split("=", 1)[0] for w in rest if w.startswith("--") and len(w) > 2]
    if _LAUNCH_GIT_INIT_LINE.search(command) or any(
            o.startswith(n) for n in named for o in ("template", "separate-git-dir")):
        return True
    _, plain = _launch_option_values(
        rest, ("-b",), ("--initial-branch", "--object-format", "--ref-format"))
    directory = "."
    for part in places + plain[:1]:
        directory = os.path.join(directory, part)
    git_dirs += _LAUNCH_GIT_INIT_DIR.findall(command)
    return not all(_launch_new_tmp_path(p) for p in [directory] + git_dirs)


_AGENT_GIT_SUBCOMMAND_REASON = (
    "A subagent runs git only with a literal subcommand word after git's documented global "
    "options: this one is built by the shell at run time (a variable, a substitution, a glob, "
    "a brace, a `~`, or words a runner adds), or an option before it is one the policy cannot "
    "read (an expanded or undocumented option, which may take the next word as its value), so "
    "the policy cannot tell it from `git init`; write the options and the subcommand out "
    "(#942).")
# A subcommand word the shell still expands: a variable or substitution (the marked parse
# keeps a `$` for each), a backtick, a glob, a brace, a tilde. An empty word is unread too.
_GIT_EXPANDED_SUBCOMMAND = re.compile(r"^$|[$`*?\[{~]")
# What in a global option's value, as typed (_word_shapes writes each quoted or escaped
# character as `q`), the shell may split into more words or expand into several (#995): an
# unquoted variable or substitution (the marked parse writes `$` for each, a backtick
# included) or a glob. `$'...'` and `$"..."` stay one word: the shape writes no `$` for
# either (_word_shapes), so any `$` left is unquoted, whatever name follows it (review of
# PR #1033). Braces the parse has already expanded into the words it reads.
_GIT_SPLIT_VALUE = re.compile(r"[$*?\[]")


def _git_typed_shapes(c):
    """The typed shape (_word_shapes) of each of the words of the command `c`, read from
    `c.raw`, whose last words are `c.words` after the prefix the parse took off. When the raw
    text is the policy's own (`c.requoted`, the words of a runner such as `find -exec`) or its
    words are not `c.words`, the typing is unknown and each word stands as it reads, so an
    expansion in it counts as unquoted (#995)."""
    words = list(c.words)
    lexed = None if c.requoted else _lex(c.raw)
    offset = len(lexed) - len(words) if lexed else -1
    if offset < 0 or any(lexed[offset + i][0] != words[i] for i in range(1, len(words))):
        return words
    return [shape for _, _, shape, _ in lexed[offset:]]


def _git_unread_global_option(word):
    """Whether a word before git's subcommand is an option the policy cannot read (#942,
    review of PR #986): its name (the part before the first `=`) holds an expansion, or it is
    none of git's documented global options, so it might take the next word as its value and
    move the subcommand. A value after `=` may expand (`--git-dir="$g"`)."""
    name, eq, _ = word.partition("=")
    if _GIT_EXPANDED_SUBCOMMAND.search(name):
        return True
    if eq:
        return name not in _GIT_GLOBAL_JOINED_OPTIONS
    return word not in _GIT_GLOBAL_VALUE_OPTIONS and word not in _GIT_GLOBAL_FLAG_OPTIONS


def _git_expanded_subcommand(marked):
    """Whether a git command among `marked` (a line's commands, parsed with substitution
    marks) has a subcommand word the shell builds at run time (#942, review of PR #986).

    The subcommand is the first word after git's global options: those with a value as the
    next word (`-C <dir>`, `-c <k=v>`, `--git-dir <path>`, ...), those with a value after `=`
    (`--git-dir=<path>`, `--exec-path=<path>`, ...), and those with none (`--no-pager`,
    `--bare`, ...). It is unread when an option before it is (`_git_unread_global_option`)
    or when an option's value holds an unquoted expansion or glob (`_GIT_SPLIT_VALUE`), which
    may split into more words (#995), and built at run time when it holds an expansion
    (`_GIT_EXPANDED_SUBCOMMAND`) or a runner's replacement string (`xargs -I`), or when it is
    missing and `xargs` appends words to the command. The parse has already taken the wrappers (`command`, `env`, `exec`,
    `nice`, `timeout`) and the path off the program, and expanded braces it can read.
    Arguments after a literal subcommand are not judged here."""
    return _git_unread_subcommand(marked) is not None


# What a reason names for the words a runner appends to a command that has no subcommand.
_APPENDED_WORDS = "(the words a runner appends)"


def _shown_word(word):
    """`word` as a reason names it: a substitution the marked parse wrote as _SUBSTITUTED
    reads `$(...)`, and an empty word `''`."""
    return word.replace(_SUBSTITUTED, "$(...)") if word else "''"


def _git_unread_subcommand(marked):
    """The word that makes the subcommand of a git command among `marked` unreadable, as a
    reason names it (`_shown_word`), or None: see `_git_expanded_subcommand`, which this
    reads for. The main session is asked with it (#1025)."""
    for c in marked:
        words = c.words
        if not words or words[0] != "git":
            continue
        operands = _LaunchOperands(words)
        k, shapes = 0, None
        while operands.has(k) and operands[k].startswith("-"):
            option = operands[k]
            if _git_unread_global_option(option):
                return _shown_word(option)
            step = 2 if option in _GIT_GLOBAL_VALUE_OPTIONS else 1
            value = k + 1 if step == 2 else k if "=" in option else None
            if value is not None and operands.has(value):
                shapes = shapes or _git_typed_shapes(c)
                if _GIT_SPLIT_VALUE.search(shapes[operands.at[value]]):
                    return _shown_word(operands[value])
            k += step
        appends, placeholders = _merged_slots(_run_time_slots(c.prefix), c.fed)
        if not operands.has(k):
            if appends:
                return _APPENDED_WORDS
            continue
        word = operands[k]
        if _GIT_EXPANDED_SUBCOMMAND.search(word) or any(p in word for p in placeholders):
            return _shown_word(word)
    return None


_GIT_EXPANDED_SUBCOMMAND_REASON = (
    "The policy cannot read the git subcommand {}: the shell builds it, or a word before it, "
    "at run time (a variable, a substitution, a glob, a brace, a `~`, an unquoted option "
    "value, or words a runner adds), so it may be a subcommand a gate asks or denies; write "
    "the options and the subcommand out (#1025).")
_EXPANDED_SUBCOMMAND_REASON = (
    "The policy cannot read the {} subcommand at {}: the shell builds it, or a word before "
    "it, at run time (a variable, a substitution, a glob, a `~`, an unquoted option value, "
    "or words a runner adds), so it may be a subcommand a deny or ask rule gates; write the "
    "options and the subcommand out (#1027).")

# The programs other than git (_git_unread_subcommand) and gh (_gh_unknown) that the shared
# rules gate on their subcommand, read level by level (#1027): each level is the options
# that take the next word as their value and, for each subcommand that takes one of its
# own, the level after it. Make's subcommand is its first target.
# docker compose's own options before its subcommand (`docker compose --help`, compose v2
# cmd/compose/compose.go; docker-compose v1's `-H`, `-c`, `--log-level` and TLS options),
# read as pflag reads them, clusters and attached values included (_compose_option_words,
# #1702). An option in none of these denies the command (_docker_unknown_option).
_COMPOSE_VALUES = frozenset({
    "-f", "--file", "-p", "--project-name", "--profile", "--env-file", "--project-directory",
    "--ansi", "--parallel", "--progress", "--workdir", "-H", "--host", "-c", "--context",
    "--log-level", "--tlscacert", "--tlscert", "--tlskey"})
_COMPOSE_LONG_FLAGS = frozenset({
    "--verbose", "--no-ansi", "--compatibility", "--dry-run", "--all-resources", "--version",
    "--help", "--tls", "--tlsverify", "--skip-hostname-check", "--"})
_COMPOSE_SHORT_FLAGS = frozenset("vh")
_COMPOSE_SHORT_VALUES = frozenset("fpHc")
_COMPOSE_LEVEL = (_COMPOSE_VALUES, {})
_GATED_SUBCOMMANDS = {
    "docker": (_DOCKER_GLOBAL_VALUES, {
        "compose": _COMPOSE_LEVEL, **{group: (frozenset(), {}) for group in (
            "builder", "buildx", "checkpoint", "config", "container", "context", "image",
            "manifest", "network", "node", "plugin", "secret", "service", "stack", "swarm",
            "system", "trust", "volume")}}),
    "docker-compose": _COMPOSE_LEVEL,
    # Make's value options, abbreviations and groups included, are _make_value_option's
    # (_gated_unread_word, #1207).
    **{program: (frozenset(), {}) for program in _MAKE_PROGRAMS},
}
_MAKE_ASSIGNMENT = re.compile(r"[^-=][^=]*=")


def _expanded_gated_subcommand(marked):
    """The program and the word (as `_shown_word` names it) of the first command among
    `marked` whose subcommand a gated program in _GATED_SUBCOMMANDS cannot be read, or None
    (#1027). A subcommand is unread when its word holds an expansion
    (`_GIT_EXPANDED_SUBCOMMAND`) or a runner's replacement string, when a word before it at
    its level (an option, an option's value, a make assignment) holds an unquoted expansion
    or glob that may split into more words or none (`_GIT_SPLIT_VALUE`), or an option's name
    an expansion, or when it is missing and a runner appends words. Arguments after a literal
    subcommand are not judged here."""
    for c in marked:
        words = c.words
        level = _GATED_SUBCOMMANDS.get(words[0]) if words else None
        if level is None:
            continue
        unread = _gated_unread_word(c, level)
        if unread is not None:
            return words[0], unread
    return None


def _gated_unread_word(c, level):
    """The unread word of `_expanded_gated_subcommand` for the command `c`, read from
    `level`, or None."""
    operands = _LaunchOperands(c.words)
    appends, placeholders = _merged_slots(_run_time_slots(c.prefix), c.fed)
    shapes = None
    k = 0
    while level is not None:
        values, subcommands = level
        while operands.has(k):
            word = operands[k]
            option = word.startswith("-") and word != "-"
            make = c.words[0] in _MAKE_PROGRAMS
            if not option and not (make and _MAKE_ASSIGNMENT.match(word)):
                break
            shapes = shapes or _git_typed_shapes(c)
            if (option and _GIT_EXPANDED_SUBCOMMAND.search(word.partition("=")[0])
                    or _GIT_SPLIT_VALUE.search(shapes[operands.at[k]])):
                return _shown_word(word)
            if make:
                takes_value = _make_value_option(word)
            elif values is _DOCKER_GLOBAL_VALUES:
                # docker's own options, clusters and attached values included (#1686).
                takes_value = _docker_option_words(word) == 2
            elif values is _COMPOSE_VALUES:
                # docker compose's own options, clusters and attached values included (#1702).
                takes_value = _compose_option_words(word) == 2
            else:
                takes_value = word in values
            if takes_value and operands.has(k + 1):
                if _GIT_SPLIT_VALUE.search(shapes[operands.at[k + 1]]):
                    return _shown_word(operands[k + 1])
                k += 1
            k += 1
        if not operands.has(k):
            return _APPENDED_WORDS if appends else None
        word = operands[k]
        if _GIT_EXPANDED_SUBCOMMAND.search(word) or any(p in word for p in placeholders):
            return _shown_word(word)
        level, k = subcommands.get(word), k + 1
    return None


# The programs _launch_git_dir_destinations reads beside git and a computed program: any
# other writes nothing it judges.
_LAUNCH_DESTINATION_PROGRAMS = (_LAUNCH_TARGET_WRITERS | _LAUNCH_OPERAND_WRITERS | {
    "sed", "dd", "patch", "curl", "wget", "tar", "bsdtar", "gtar", "unzip", "cpio", "pax",
    "7z", "7za", "7zr"})


def _launch_git_dir_destinations(words):
    """The paths a command writes, and the sources it links or binds, as two lists (#942).

    A copy program writes its `-t` directory or its last operand (the current directory for
    `ln` with one operand); `tee`, `touch`, `chmod`, an in-place `sed` and the compressors
    write each operand; `dd` its `of=`; an archive program the directory it extracts into
    (`_launch_tar_writes`); `patch` its `-d` directory, its `-o` file, its file operand, and
    the current directory; `git apply` its `--directory`; `curl` and `wget` their output file
    or directory. A link (`ln`, `cp -s`, `cp -l`, `mount --bind`) also returns its sources."""
    if not words:
        return [], []
    name = os.path.basename(words[0])
    if not name or _LAUNCH_VARIABLE.search(words[0]):
        # A program the shell computes may be any writer: each operand may be written.
        return _launch_operands(words), []
    if name == "git":
        return _launch_git_writes(_LaunchOperands(words)), []
    if name in _LAUNCH_FILTER_WRITERS:
        return _launch_filter_outputs(words), []
    if _launch_file_compiles(words):
        # `file -C` writes `<name>.mgc` for each magic file, beside it or in the current
        # directory (#1892).
        magic, _ = _launch_option_values(_launch_operands(words), ("-m",), ("--magic-file",))
        return magic + ["."], []
    if name not in _LAUNCH_DESTINATION_PROGRAMS:
        return [], []
    operands = _launch_operands(words)
    if name in _LAUNCH_TARGET_WRITERS:
        if name == "mount" and not (set(operands) & _LAUNCH_BINDS
                                    or any("bind" in w for w in operands)):
            return [], []
        dirs, files = _launch_option_values(operands, ("-t",), ("--target-directory",))
        if dirs:
            targets, sources = dirs, files
        elif name in ("ln", "link") and len(files) == 1:
            targets, sources = ["."], files
        else:
            targets, sources = files[-1:], files[:-1]
        links = (name in _LAUNCH_LINKERS or name == "mount"
                 or name == "cp" and any(w in ("--symbolic-link", "--link")
                                         or re.fullmatch(r"-[A-Za-z]*[sl][A-Za-z]*", w)
                                         for w in operands))
        return targets, sources if links else []
    if name in _LAUNCH_OPERAND_WRITERS:
        files = [w for w in operands if not w.startswith("-")]
        return (files[1:] if name in ("chmod", "chown", "chgrp") else files), []
    if name == "sed":
        if not any(_LAUNCH_SED_WRITE.search(w) for w in operands):
            return [], []
        files = [w for w in operands if not w.startswith("-")]
        scripted = any(w in ("-e", "-f") or w.startswith(("--expression", "--file"))
                       for w in operands)
        return (files if scripted else files[1:]), []
    if name == "dd":
        return [w[3:] for w in operands if w.startswith("of=")], []
    if name == "patch":
        dirs, rest = _launch_option_values(operands, ("-d", "-o"), ("--directory", "--output"))
        return dirs + rest[:1] + ["."], []
    if name in ("curl", "wget"):
        outputs, _ = _launch_option_values(
            operands, ("-o", "-O", "-P"), ("--output", "--output-dir", "--directory-prefix",
                                           "--output-document"))
        bare = name == "wget" or any(w in ("-O", "--remote-name") for w in operands)
        return outputs + (["."] if bare else []), []
    return _launch_tar_writes(name, operands), []


# A `date` format that prints only digits and `-`, `_`, `:` (#997, #1204): the numeric
# conversions, zero-padded, and `%%`. A letter, a `.`, or a `/` in the literal text, or a
# conversion that prints a name or pads with spaces, keeps the format out.
_LAUNCH_DATE_NUMERIC = re.compile(r"\+(?:%[sYmdHMSyjuwNGgVUWC%]|[0-9_:-])+")
_LAUNCH_DATE_UTC = frozenset({"-u", "--utc", "--universal"})


def _launch_place(c):
    """Whether a command in a substitution prints only a place, never text it was given to
    build `.git` from (#942): a program of `_LAUNCH_PLACE_PROGRAMS` whose words hold no glob
    and no expansion (`realpath .g*` prints `.git`), `date` without a `+format` or with a
    numeric one (`_LAUNCH_DATE_NUMERIC`) and no option but `-u`, or a git subcommand of
    `_LAUNCH_PLACE_GIT`."""
    words = list(c.words)
    if c.prefix or not words:
        return False
    name, args = os.path.basename(words[0]), words[1:]
    if name == "git":
        k = 0
        while k < len(args) and args[k].startswith("-"):
            k += 2 if args[k] in ("-c", "-C") else 1
        return k < len(args) and args[k] in _LAUNCH_PLACE_GIT
    if any(_LAUNCH_GLOB_CHARS.search(w) or _LAUNCH_EXPANDS.search(w) for w in args):
        return False
    if name == "date":
        formats = [w for w in args if w.startswith("+")]
        if not formats:
            return True
        # A numeric format prints digits and separators only, never `.git` (#997, #1204).
        return (len(formats) == 1 and _LAUNCH_DATE_NUMERIC.fullmatch(formats[0]) is not None
                and all(w in _LAUNCH_DATE_UTC for w in args if w not in formats))
    return name in _LAUNCH_PLACE_PROGRAMS


def _launch_chdirs(prefix):
    """The directories a command's prefix runs it in (`env -C dir`, `sudo --chdir=dir`)."""
    words, found = list(prefix), []
    for k, word in enumerate(words):
        if word in _LAUNCH_CHDIR_OPTIONS and k + 1 < len(words):
            found.append(words[k + 1])
        elif word.startswith("--chdir="):
            found.append(word.split("=", 1)[1])
    return found


def _launch_git_component(part, dotglob):
    """Whether a path component may be the git directory: `.git` in any case, or a glob that
    matches it and starts as bash requires to match a leading dot (`.g?t`, `.gi[t]`), or any
    glob that matches it once `dotglob` is set on the line (#942)."""
    if part.lower() == ".git":
        return True
    if not _LAUNCH_GLOB_CHARS.search(part) or not (dotglob or part[:1] not in "*?["):
        return False
    return bool(_launch_glob(part).fullmatch(".git"))


# The programs whose words _LaunchLine reads for the names a line assigns or reads.
_LAUNCH_LINE_PROGRAMS = frozenset({"for", "read", "mapfile", "readarray", "printf"}) | (
    _LAUNCH_DECLARATIONS)


class _LaunchLine:
    """What a line tells about the paths it writes (#942): the variables it assigns
    (`values`: a name to the words assigned to it, expansions kept), the names it reads at
    run time (`read`), whether it names the git directory (`mention`), whether a
    substitution on it may print any text (`opaque`), and whether `dotglob` is set. The text
    of the line, which in a chain holds the rest of the line once for each command, is
    written and searched only when a path is judged (`mention`, `dotglob`)."""

    def __init__(self, command, commands, segments, substitutions):
        self._command, self._commands = command, commands
        self.opaque = any(not _launch_place(c) for sub in substitutions for c in _commands(sub))
        self.values, self.read, self.appended = {}, set(), set()
        for segment in segments:
            words = [w[0] for w in (_lex(segment) or [])]
            k = 0
            while k < len(words) and words[k] in _KEYWORDS:
                k += 1
            if k < len(words) and words[k] in _LAUNCH_DECLARATIONS:
                k += 1
                while k < len(words) and words[k].startswith("-"):
                    k += 1
            for word in words[k:]:
                match = _LAUNCH_ASSIGNMENT.fullmatch(word)
                if not match:
                    break
                self._assign(match.group(1), match.group(2), word)
        for c in commands:
            for word in c.prefix:
                match = _LAUNCH_ASSIGNMENT.fullmatch(word)
                if match:
                    self._assign(match.group(1), match.group(2), word)
            name = c.words[0] if c.words else ""
            if name not in _LAUNCH_LINE_PROGRAMS:
                continue
            words = list(c.words)
            if name == "for" and len(words) > 1:
                if words[2:3] != ["in"]:
                    self.read.add(words[1])
                for value in words[3:]:
                    self._assign(words[1], value)
            elif name in ("read", "mapfile", "readarray"):
                self.read.update(w for w in words[1:] if re.fullmatch(r"[A-Za-z_]\w*", w))
            elif name == "printf" and "-v" in words[1:-1]:
                self.read.add(words[words.index("-v", 1) + 1])
            elif name in _LAUNCH_DECLARATIONS:
                for word in words[1:]:
                    match = _LAUNCH_ASSIGNMENT.fullmatch(word)
                    if match:
                        self._assign(match.group(1), match.group(2), word)

    @functools.cached_property
    def _text(self):
        return _launch_searched_text(self._command, self._commands)

    @functools.cached_property
    def mention(self):
        return bool(_LAUNCH_GIT_DIR_MENTION.search(self._text))

    @functools.cached_property
    def dotglob(self):
        return "dotglob" in self._text or "GLOBIGNORE" in self._text

    def _assign(self, name, value, word=""):
        """Record the value the line assigns to `name` in the assignment `word`. An
        append (`D+=t`) joins its value to the one before, which the policy does not do:
        the name keeps each value as a spelling, as on the base, for the rules that judge
        a word by its spellings (the main checkout, the protected destinations), and
        `expand` also answers it with the kind of a name read at run time (#1892; review
        of PR #1903)."""
        self.values.setdefault(name, []).append(value)
        if _LAUNCH_APPEND.match(word):
            self.appended.add(name)

    def expand(self, word, depth=0):
        """The literal spellings of `word` once the variables the line assigns literally are
        replaced, and the worst source of what stays unread: None (nothing), "env" (a variable
        the line does not assign), "sub" (a substitution), "nested" (such a variable inside
        the one value the line assigns to a variable, `D=$PWD/sub`, #1860), or "read" (a name
        the line reads at run time, a name it appends to with `+=`, whose values stay
        spellings, a transformed or computed variable the line assigns, or
        such a variable inside a value of a variable the line assigns more than once)."""
        kinds, spellings = [], [""]
        pos = 0
        for match in _LAUNCH_VARIABLE.finditer(word):
            literal = word[pos:match.start()]
            spellings = [s + literal for s in spellings]
            pos = match.end()
            braced, simple = match.group(1), match.group(2)
            name = simple or (braced if braced and re.fullmatch(r"[A-Za-z_]\w*", braced)
                              else None)
            inner = re.match(r"[!#]?([A-Za-z_]\w*)", braced or "")
            assigned = name or (inner.group(1) if inner else None)
            if match.group(0) == _SUBSTITUTED or match.group(0) == "`":
                kinds.append("sub")
            elif assigned in self.read:
                kinds.append("read")
            elif name in self.values and depth < 3:
                found = []
                once = len(self.values[name]) == 1
                if name in self.appended:
                    kinds.append("read")
                for value in self.values[name]:
                    sub_spellings, kind = self.expand(value, depth + 1)
                    if kind in ("env", "nested"):
                        kind = "nested" if once else "read"
                    if kind:
                        kinds.append(kind)
                    found += sub_spellings
                spellings = [s + f for s in spellings for f in found][:64]
                continue
            elif assigned in self.values:
                kinds.append("read")
            else:
                kinds.append("env")
            spellings = [s + "$" for s in spellings]
        spellings = [s + word[pos:] for s in spellings]
        worst = max(kinds, key=("env", "sub", "nested", "read").index) if kinds else None
        return spellings, worst

    def _spell_git(self, spellings):
        return any(_launch_git_component(p, self.dotglob)
                   for spelling in spellings for p in spelling.split("/"))

    def _glued_git(self, spellings):
        """Whether a component of a spelling holds an unread expansion (the `$` that
        `expand` leaves) glued to text, and may be `.git` once the expansion has a value:
        the component matches `.git` with each `$` read as any text (#1892). A component
        that is an expansion alone, or expansions around a lone `.` (`$NAME.$EXT`), is
        read as before: the policy cannot tell what it names, and the line's other words
        decide."""
        for spelling in spellings:
            for part in spelling.split("/"):
                text = part.replace("$", "")
                if "$" in part and text not in ("", ".") and _launch_glob(
                        part.replace("$", "*")).fullmatch(".git"):
                    return True
        return False

    def spells_git(self, word):
        """Whether a spelling of `word` has a `.git` component: the policy read the word as
        a path in the git directory, whatever else of it stays unread (#1860)."""
        return self._spell_git(self.expand(word)[0])

    def git_path(self, word, cd=False):
        """Whether a written path or a cd target may be in the git directory: a spelling with
        a `.git` component (`_launch_git_component`), a name read at run time, a substitution
        that may print any text, or any expansion on a line that names the git directory.

        An environment variable inside the one value the line assigns to a variable (kind
        "nested") counts as a name read at run time, but for the target of a `cd` or `pushd`
        (`cd`) on a line with no substitution that may print any text (#1773, #1860): that
        target is judged as the path written out, and is the git directory when the line
        names the git directory, or when a spelling of it does or has a `.git` component,
        as typed or once its unread variables are taken as empty (`D=$X.gi; cd ${D}t`).

        A component in which an unread variable is glued to text may spell the git
        directory with the variable's value (`$X.git`, `.gi$T`, `${X}t`), and is a path in
        it (`_glued_git`, #1892)."""
        spellings, kind = self.expand(word)
        if self._spell_git(spellings):
            return True
        if kind is not None and self._glued_git(spellings):
            return True
        if kind == "nested" and cd and not self.opaque:
            return self.mention or any(
                _LAUNCH_GIT_DIR_MENTION.search(form)
                or any(_launch_git_component(p, self.dotglob) for p in form.split("/"))
                for spelling in spellings for form in (spelling, spelling.replace("$", "")))
        if kind in ("read", "nested") or kind == "sub" and self.opaque:
            return True
        return kind is not None and self.mention


def _launch_sed_prints(c):
    """Whether the command `c` is a `sed` that writes no file, so its operands are files it
    reads and none is a destination (#1860, template ADR 0070, Classes added with ticket
    104.2): the bare program as typed, with no prefix and run by no runner (`xargs sed` may
    add `-i`), which the command test accepts (`_launch_inert_sed`: scripts of `s`, `d` and
    `p` only, no script file, no word that holds an expansion or a glob), which has no
    `-i` or `--in-place` among its words, and in which no word from the first operand on
    starts with `-` (`_launch_sed_options_first`: the command test takes a later
    `--expression=SCRIPT` for an option and does not read its script).
    `_launch_git_dir_destinations` reads the `w` of a file operand (`.git/worktrees`) as a
    `w` command; every other sed keeps that reading."""
    if c.words[0] != "sed" or c.prefix or c.requoted or _shell_words(c.raw)[:1] != ["sed"]:
        return False
    words = list(c.words)
    return (_launch_inert_sed(words) and not _launch_sed_in_place(words)
            and _launch_sed_options_first(words, _launch_sed_scripts(words)))


def _launch_sed_options_first(words, scripts):
    """Whether no word of the sed `words` starts with `-` from its first operand on, so sed
    runs the scripts `_launch_sed_scripts` found (`scripts`) and no other (#1860, review of
    PR #1891): GNU sed reads an option wherever it stands, and in `sed -n 1p f -e 'w g'`
    and `sed 1p --expression='w g' f` the script is the later option, `1p` a file. The
    first operand is the first word that is no option and no value of an `-e` or
    `--expression`, or the word after a `--`; each of `scripts` stands at or before it.
    This reads no option: a later `-s`, `--`, or `-` keeps the sed out too, and what an
    option before the operand may be is the caller's test (`_launch_inert_sed`)."""
    k = 1
    while k < len(words) and words[k].startswith("-") and words[k] != "-":
        if words[k] == "--":
            k += 1
            break
        k += 2 if words[k] in ("-e", "--expression") else 1
    return (all(i <= k for i in scripts)
            and not any(word.startswith("-") for word in words[k:]))


# The long options of GNU sed and what each takes (#1892): a script, a script file, a
# value in the next word, or nothing the policy needs (`--in-place` takes its suffix after
# `=` only). getopt accepts any prefix of a name, so `--expr=S` is a script and `--fil=F` a
# script file. The short options that take nothing, GNU's and BSD's.
_LAUNCH_SED_LONG_OPTIONS = {
    "expression": "script", "file": "file", "line-length": "value", "in-place": None,
    "quiet": None, "silent": None, "regexp-extended": None, "separate": None,
    "unbuffered": None, "null-data": None, "zero-terminated": None, "debug": None,
    "posix": None, "sandbox": None, "follow-symlinks": None, "binary": None, "help": None,
    "version": None}
_LAUNCH_SED_FLAGS = frozenset("nEruszab")
# The git directory named in a sed script that is not inert: the name with any text glued
# before it, since the file name of a `w` command may follow the `w` at once (`w.git/x`).
# A longer name that only starts alike (`.gitignore`, `.github`) is another file.
_LAUNCH_SED_GIT_NAME = re.compile(r"\.git(?![\w-])", re.IGNORECASE)
_LAUNCH_SED_PROGRAMS = frozenset({"sed", "gsed"})
# The programs that write an operand a runner hands them (the second pass of
# `_launch_git_dir_writes`): those the rule reads for a destination, a sed, and the
# filters that write the file an operand names (`uniq IN OUT`, `sort -o OUT`, the prefix
# of `split` and `csplit`; review of PR #1903).
_LAUNCH_FED_WRITERS = (_LAUNCH_DESTINATION_PROGRAMS | _LAUNCH_SED_PROGRAMS
                       | _LAUNCH_FILTER_WRITERS)
# One word of a simple command as typed: quoted parts, escaped characters, and bare text.
_LAUNCH_TYPED_WORD = re.compile(r"""(?:'[^']*'|"(?:[^"\\]|\\.)*"|\\.|[^\s'"\\])+""",
                                re.DOTALL)


def _launch_sed_reading(words, permute, suffix):
    """The scripts a sed runs, as (text, index of its word) pairs, read as one sed reads
    its words (#1892), or None when a script comes from a file or the policy cannot tell
    what an option takes: `-f`, `--file` or an abbreviation of it, a script file glued to a
    cluster (`-nf F`), `-l`, an option the policy does not know, and an option that misses
    its value.

    A script is the value of each `-e` (the next word, or the rest of its cluster: `-eS`,
    `-neS`), of each `--expression` or an abbreviation of it (`--expr=S`, `--e S`), or,
    with none of them, the first operand. With `permute`, an option is read wherever it
    stands, as GNU sed reads it (`sed 1p f -e S` runs `S`, and `1p` is a file); without,
    the options end at the first operand, as BSD sed and a POSIX getopt read them. With
    `suffix`, a `-i` or `-I` that ends its word takes the next word for its backup
    suffix, as BSD sed does, so the script is the word after it."""
    scripts, operands, given, options, k = [], [], False, True, 1
    while k < len(words):
        word = words[k]
        k += 1
        if not options or not word.startswith("-") or word == "-":
            operands.append((word, k - 1))
            options = options and permute
            continue
        if word == "--":
            options = False
            continue
        if word.startswith("--"):
            name, equals, value = word[2:].partition("=")
            kinds = {kind for option, kind in _LAUNCH_SED_LONG_OPTIONS.items()
                     if option.startswith(name)}
            if not kinds or "file" in kinds:
                return None
            if "script" in kinds:
                given = True
                if equals:
                    scripts.append((value, k - 1))
                elif k < len(words):
                    scripts.append((words[k], k))
                    k += 1
                else:
                    return None
            elif not equals and ("value" in kinds
                                 or suffix and "in-place".startswith(name)):
                k += 1
            continue
        for i, flag in enumerate(word[1:], 2):
            if flag == "e":
                given = True
                if word[i:]:
                    scripts.append((word[i:], k - 1))
                elif k < len(words):
                    scripts.append((words[k], k))
                    k += 1
                else:
                    return None
                break
            if flag in "iI":
                # GNU sed takes the rest of the word for the suffix; BSD sed, when the
                # word ends here, the next word.
                k += 1 if suffix and not word[i:] else 0
                break
            if flag not in _LAUNCH_SED_FLAGS:
                return None
    return scripts if given else scripts + operands[:1]


def _launch_sed_names_git(script):
    """Whether the text of a sed script that is not inert names the git directory, as
    typed or once its quotes and backslashes are gone (an `e` command hands its text to a
    shell): `_LAUNCH_GIT_DIR_CODE`, or the name glued to other text
    (`_LAUNCH_SED_GIT_NAME`). The file name of a `w` is taken as typed, so a glob in the
    script is no name: `.*` in a script that is not inert stays a regular expression."""
    return any(_LAUNCH_GIT_DIR_CODE.search(form) or _LAUNCH_SED_GIT_NAME.search(form)
               for form in (script, re.sub(r"['\"\\]", "", script)))


def _launch_sed_glued_git(spelling):
    """Whether the spelling of a sed script, in which `expand` left a `$` for each
    expansion it cannot read, holds a file name that may be the git directory once the
    expansions have values (review of PR #1903; the sed twin of `_LaunchLine._glued_git`):
    `w .gi$T/config`, `s/a/b/w ${X}git/x`, `r .g${Y:-i}t/x`. A file command may stand
    anywhere in a script that is not inert and its name may follow it at once
    (`w.gi$T/x`), so each run of text between blanks, slashes and semicolons is tried
    from each of its characters: a tail of it that holds an expansion beside text other
    than a lone `.`, and that is `.git` with each expansion read as any text."""
    for form in (spelling, re.sub(r"['\"\\]", "", spelling)):
        for part in re.split(r"[\s/;]+", form):
            for start in range(len(part)):
                tail = part[start:]
                if "$" not in tail:
                    break
                if tail.replace("$", "") not in ("", ".") and _launch_glob(
                        tail.replace("$", "*")).fullmatch(".git"):
                    return True
    return False


def _launch_typed_literals(c):
    """For each word of the command `c`, whether the shell expands nothing in it as typed
    (#1892): the word is made of single-quoted parts and of bare text that holds no `$`,
    backtick, backslash or double quote, so a `$` in it is text (`sed -n '$p'`). A word
    the policy cannot place in the typed command counts as one the shell may expand."""
    words = list(c.words)
    typed = [] if c.requoted else _LAUNCH_TYPED_WORD.findall(c.raw)
    typed = typed[len(typed) - len(words):] if len(typed) >= len(words) else []
    return [bool(typed) and typed[i].replace("'", "") == word
            and not re.search(r"[$`\\\"]", re.sub(r"'[^']*'", "", typed[i]))
            for i, word in enumerate(words)]


# What stands outside quotes in a command as typed, once these are removed: a quoted part
# or an escaped character.
_LAUNCH_QUOTED_PART = re.compile(r"""'[^']*'|"(?:[^"\\]|\\.)*"|\\.""", re.DOTALL)
# An expansion that may be more than one word inside double quotes: the positional
# parameters, an array, or the names an indirect expansion lists.
_LAUNCH_MANY_WORDS = re.compile(r"\$\{?@|\[@\]|\$\{!")
# An assignment, anywhere on a line, to a variable that says where the shell finds its
# programs or what it runs first: `_record_renamed` reads one only among a command's words.
_LAUNCH_PATH_SET = re.compile(r"(?<![\w$])(?:PATH|BASH_ENV|ENV)\+?=")


# A `&` that puts a command in the background: not `&&`, `|&`, `>&`, `<&` or `&>`.
_LAUNCH_BACKGROUND = re.compile(r"(?<![&|<>])&(?![&>])")
# A segment that only assigns one variable, with its quoted parts removed: no blank, so
# no command follows the assignment, and no operator. The name is lowercase or one capital
# letter, so it is none a program or the shell reads from the environment (`LD_PRELOAD`,
# `LC_ALL`, `IFS`, `TMPDIR`, `PATH`): assigned, such a variable that is exported already
# changes what the next command loads or how the shell reads the line.
_LAUNCH_ASSIGNMENT_ONLY = re.compile(
    r"(?:[a-z][a-z0-9_]*|[A-Z])\+?=[^\s;&|()<>`]*", re.ASCII)
# What ends such an assignment before the next command of the line.
_LAUNCH_ASSIGNMENT_END = re.compile(r"[ \t]*[;\n][ \t\n]*")
# In a command with its quoted parts removed, what makes it more than words and output
# redirections: an operator, a group, an input redirection, a second line.
_LAUNCH_NOT_ALONE = re.compile(r"[<&|;(){}\n]")
# A word the shell leaves as typed, but for the expansions inside its double quotes: one
# double-quoted string from its first character to its last (after `--expression=` at
# most), or literal text, bare or in single quotes, with no glob character, brace, tilde,
# backslash, `!`, `^` or `#`. Then a command typed in such words, separated by blanks, a
# `>` or `>>` before a word at most: no pathname, brace or tilde expansion rewrites it.
_LAUNCH_SANDBOX_WORD = (
    r"""(?:(?:--expression=)?"(?:[^"\\]|\\.)*"|(?:[\w./:=,@%+-]|'[^']*')+)""")
_LAUNCH_SANDBOX_TYPED = re.compile(
    _LAUNCH_SANDBOX_WORD + r"(?:[ \t]+(?:>>?[ \t]*)?" + _LAUNCH_SANDBOX_WORD + ")*",
    re.DOTALL)
# A process substitution or a coprocess: a command that runs beside the line's own.
_LAUNCH_SIDE_COMMAND = re.compile(r"[<>]\(|\bcoproc\b")
# A default value that starts with a dash, as the whole of a word: `${O:--n}`, `${O--i}`.
_LAUNCH_DASH_DEFAULT = re.compile(r"\$\{\w+:?[-=]-")
# A backup suffix that names another directory or holds a glob character (GNU sed puts the
# base name in place of a `*`, and a `/` makes the suffix a path).
_LAUNCH_SED_SUFFIX_PATH = re.compile(r"[*?\[/]")


def _launch_sed_hidden_option(words, line):
    """The word of a sed that hides an option from the readings of the sed rule, or None
    (#1907, AC7; template ADR 0070, the "deny (was allow)" row of issue #1907).

    - A word that holds an expansion and that the policy reads as text starting with a
      dash: a variable the line assigns such a literal (`O=-n; sed $O "$(cat p)" f`,
      `F=-i; sed 's/a/b/' $F .git/config`, quoted or not, `${O}`, two options in one
      value), or a default value that starts with one (`${O:--n}`). The shell makes it
      an option, and `_launch_sed_reading` read it as the script or as a file, so the
      script the sed runs, or its in-place edit, was not judged. A lone `-` is standard
      input, and a variable holding a file name or a line number is read as before.
    - An in-place suffix that holds a glob character or a slash, in each spelling of the
      option (`-i'.gi?/hooks/*'`, `-ni/tmp/x/*`, `--in-place=bak/*`): GNU sed writes the
      backup copy to that path, which the destination reading does not list."""
    for k, word in enumerate(words[1:], 1):
        if _LAUNCH_VARIABLE.search(word):
            spellings = line.expand(word)[0]
            if (any(s.startswith("-") and s != "-" for s in spellings)
                    and not word.startswith("-") or _LAUNCH_DASH_DEFAULT.match(word)):
                return word
        if word == "--":
            break
        if words[k - 1] in ("-e", "--expression") or not word.startswith("-"):
            continue
        if word.startswith("--"):
            name, equals, suffix = word[2:].partition("=")
            if not (name and equals and "in-place".startswith(name)):
                continue
        else:
            flags = word[1:].partition("e")[0]
            at = min((flags.find(f) for f in "iI" if f in flags), default=-1)
            if at < 0:
                continue
            suffix = flags[at + 1:] + word[1 + len(flags):]
        if _LAUNCH_SED_SUFFIX_PATH.search(suffix):
            return word
    return None


def _launch_line_is_command(command, segments, substitutions):
    """Whether the line `command` is, character for character, one command (#1907, review
    of PR #1909): the last of `segments` (the line's commands as `_split` marks them,
    with its `substitutions`), after segments that each only assign one variable
    (`_LAUNCH_ASSIGNMENT_ONLY`) and end with a `;` or a newline.

    The line is spelled again from the segments, each mark replaced by its substitution
    as typed (`$(...)`, backticks, `$((...))`), and compared with the line from its first
    character to its last. Nothing is looked for in the line, so no text of a
    substitution can stand for a command: any character the segments do not account
    for (a pipe, `&&`, a `&`, a brace or parenthesis of a group, a comment, a
    here-document body) fails the comparison. A backslash and newline inside the
    command continue it and are part of its segment."""
    text, at, bodies = command.strip(" \t\n"), 0, iter(substitutions)
    for j, segment in enumerate(segments):
        if j:
            separator = _LAUNCH_ASSIGNMENT_END.match(text, at)
            if separator is None:
                return False
            at = separator.end()
        if j + 1 < len(segments) and not _LAUNCH_ASSIGNMENT_ONLY.fullmatch(
                _LAUNCH_QUOTED_PART.sub("", segment)):
            return False
        for k, piece in enumerate(segment.split(_SUBSTITUTED)):
            if k:
                body = next(bodies, None)
                if body is None:
                    return False
                typed = (["$" + body] if body.startswith("((") else []) + [
                    "$(" + body + ")", "`" + body + "`"]
                typed = next((t for t in typed if text.startswith(t, at)), None)
                if typed is None:
                    return False
                at += len(typed)
            if not text.startswith(piece, at):
                return False
            at += len(piece)
    return at == len(text) and next(bodies, None) is None


def _launch_sed_sandboxed(c, command, commands, segments, substitutions):
    """Whether the command `c` is a `sed` in sandbox mode whose scripts may hold a value
    the policy cannot read (#1907, template ADR 0070, the row of issue #1907). With
    `--sandbox`, GNU sed refuses a script that holds a command that writes a file, reads
    one or runs a program (`e`, `r`, `R`, `w`, `W`, the `e` and `w` flags of `s`), whatever
    its text is, before it reads a line; `tests/test_sed_sandbox.py` probes that on the
    host. A sed that does not know the option fails on it when it is the first word
    after `sed`; after a bare `-i`, BSD sed takes it for the backup suffix and runs the
    script outside sandbox mode.

    The option makes the script harmless, not what the sed prints or the file it writes,
    which hold the value. So the allow holds only when the policy can tell that the
    line is this one sed and nothing else, and reads the sed whole:

    - the line `command` is the sed, after plain assignments at most
      (`_launch_line_is_command`, with `segments` and `substitutions`, the `_split` of the
      line): no pipe on either side, no list operator, no background, no group, no
      comment. A sed in text a shell reads again (`eval "..."`, `bash -c "..."`, a
      heredoc of a shell) or in a substitution is not the line;
    - no process substitution and no coprocess anywhere on the line
      (`_LAUNCH_SIDE_COMMAND`), and no `&` in a substitution (`_LAUNCH_BACKGROUND`), whose
      command would still run once the sed has written its file. The commands of a
      substitution are judged as on any line;
    - the bare program as typed, with no prefix and run by no runner, on a line that
      renames no program (`_record_renamed`) and assigns no `PATH` (`_LAUNCH_PATH_SET`);
    - outside quotes, no operator, group or input redirection (`_LAUNCH_NOT_ALONE`), and
      at most one output redirection, `>` or `>>` after a blank, to a literal path the
      policy read (`_launch_redirects`). A target in the git directory is the
      destination reading's, as for any redirection;
    - `--sandbox` spelled exactly, as the first word after `sed`: no option stands
      before it, an in-place option and an `-e` script included (GNU sed compiles an
      `-e` script as it reads that option, so one before `--sandbox` is not refused);
    - no other option but those an inert sed may take (`_LAUNCH_SED_INERT_OPTIONS`, a
      cluster of `nEsuzr`) and no `--`: a backup suffix on `-i` writes a second file, and
      `--follow-symlinks` the target of a link;
    - no word that starts with `-` from the first operand on (`_launch_sed_options_first`);
    - every word typed so that the shell leaves it one word (`_LAUNCH_SANDBOX_TYPED`,
      second review of PR #1909): literal text, or one double-quoted string from its
      first character to its last. A `*`, `?` or `[` glued to the quoted script
      (`"s/a/$(cat v)/"* f`) makes the shell expand the word into the script and file
      operands whose directory comes from the value, which no reading lists; a `~`, a
      `{` and a backslash outside quotes are refused the same way;
    - every expansion inside double quotes, in a script, and none that may be more than
      one word (`_LAUNCH_MANY_WORDS`): an unquoted one may split into an `-i` and a file;
    - a script that is the first operand starts with literal text, so no value makes it
      an option; one given with `-e` or `--expression` is that option's value;
    - every other word is literal, with no expansion and no glob.

    Its file operands and an in-place edit are read as for any sed
    (`_launch_git_dir_destinations`, `_launch_sed_write`). Any doubt denies."""
    words = list(c.words)
    if (words[:2] != ["sed", "--sandbox"] or c.prefix or c.requoted or c.hidden
            or c.runtime or c.unread or c.fed != _NOT_FED
            or _shell_words(c.raw)[:2] != ["sed", "--sandbox"]
            or not segments or segments[-1] != c.raw
            # Two commands with one text, one typed and one read again, are not told apart.
            or sum(1 for other in commands if other.raw == c.raw) != 1
            or _record_renamed(command, commands) or _LAUNCH_PATH_SET.search(command)
            or _LAUNCH_SIDE_COMMAND.search(command)
            or any(_LAUNCH_BACKGROUND.search(body) for body in substitutions)
            or not _launch_line_is_command(command, segments, substitutions)):
        return False
    outside = _LAUNCH_QUOTED_PART.sub("", c.raw)
    if (_LAUNCH_NOT_ALONE.search(outside) or "$" in outside or "`" in outside
            or _LAUNCH_MANY_WORDS.search(c.raw)
            or not _LAUNCH_SANDBOX_TYPED.fullmatch(c.raw)):
        return False
    redirections = re.findall(r"(.?)(>+)", outside)
    own = _launch_redirects([c.raw])[0]
    if (len(redirections) > 1 or len(own) != len(redirections)
            or any(before not in (" ", "\t") or operator not in (">", ">>")
                   for before, operator in redirections)
            or any(unread or _LAUNCH_UNREAD_WORD.search(target) for target, unread in own)):
        return False
    scripts, given, k = set(), False, 2
    while k < len(words) and words[k].startswith("-"):
        word = words[k]
        k += 1
        if word in ("-e", "--expression") or word.startswith("--expression="):
            given = True
            if "=" not in word:
                k += 1
            scripts.add(k - 1)
        elif (word == "--" or word not in _LAUNCH_SED_INERT_OPTIONS
              and not _LAUNCH_SED_INERT_CLUSTER.fullmatch(word)):
            return False
    if k > len(words) or any(w.startswith("-") for w in words[k:]):
        return False
    if not given and k < len(words):
        if words[k].startswith(("$", "`")):
            return False
        scripts.add(k)
    return not any(_LAUNCH_UNREAD_WORD.search(word)
                   for i, word in enumerate(words) if i not in scripts)


def _launch_sed_write(c, line, in_git, sandboxed=False, note=None):
    """The word of the sed command `c` that may write into the git directory through a
    script, or None (#1892, template ADR 0070, the rows of issue #1892): the destination
    reading (`_launch_git_dir_destinations`) lists the file operands of a sed, and the
    target of a `w`, `W` or `s///w` stands in a script.

    Every script any sed may read in the words is judged (`_launch_sed_reading`, as GNU
    sed, as BSD sed, and as BSD sed in place). A sed is such a write when:

    - a reading gives none: a script file, which the policy cannot read, an option it
      does not know, or a script from standard input (`-f -`). The program word is
      returned;
    - a script holds an expansion the policy cannot read: a name read at run time, a
      variable assigned from another, a substitution that may print any text, or any
      expansion on a line that names the git directory or after a `cd` into it
      (`in_git`), as for a destination (`_LaunchLine.git_path`);
    - a spelling of a script is not inert (`_launch_sed_inert`) and names the git
      directory (`_launch_sed_names_git`), or may name it once an expansion glued
      inside the name has a value (`_launch_sed_glued_git`), or stands after a `cd`
      into it, where a relative `w` target is a file of it.

    A script of `s`, `d` and `p` commands writes nothing, and a `w` whose literal target
    is outside the git directory writes there. A `$` in a word typed in single quotes is
    text (`_launch_typed_literals`).

    A sed in sandbox mode (`sandboxed`, `_launch_sed_sandboxed`, #1907) runs no command
    that writes, so a value the policy cannot read in its script is no write: of the
    second item, only an expansion on a line that names the git directory, or after a
    `cd` into it, still counts. A dict given as `note` gets True under "sandbox" when the
    word is returned for a value that the sandboxed form would pass."""
    words = list(c.words)
    hidden = _launch_sed_hidden_option(words, line)
    if hidden is not None:
        return hidden
    readings = [_launch_sed_reading(words, permute, suffix)
                for permute, suffix in ((True, False), (False, False), (False, True))]
    if any(reading is None for reading in readings):
        return words[0]
    literal = _launch_typed_literals(c)
    for script, index in dict.fromkeys(pair for reading in readings for pair in reading):
        spellings, kind = ([script], None) if literal[index] else line.expand(script)
        named = kind is not None and (line.mention or in_git)
        if named or not sandboxed and (
                kind in ("read", "nested") or kind == "sub" and line.opaque):
            if note is not None:
                note["sandbox"] = not named
            return script
        for spelling in spellings:
            read = spelling.replace("$", "1") if kind else spelling
            if not _launch_sed_inert(read) and (
                    in_git or _launch_sed_names_git(spelling)
                    or kind is not None and _launch_sed_glued_git(spelling)):
                return script
    return None


def _launch_git_dir_writes(command, marked=None, coder=None):
    """Whether a line writes into the git directory, by any spelling the policy can see (#942,
    review of PR #986).

    The words keep a mark for each substitution and every variable, so no expansion leaves a
    path before it is judged. A redirection target or a destination of a file-writing program
    (`_launch_git_dir_destinations`) is a write into the git directory when it may be there
    (`_LaunchLine.git_path`), as is a relative destination after a `cd` or `pushd` into it;
    so is a link or bind whose source may be the git directory or holds any expansion, and
    inline code given to an interpreter on a line that names the git directory. git's own
    subcommands, which write the git directory themselves, are not judged here.

    The text filters' outputs (`sort -o`, `uniq in out`, `split`) are destinations, a
    `coproc` is judged as the command it runs, and code that joins string literals into
    `.git`, a program the shell builds, a shell, `eval`, or `source`, and a script that a
    variable names, the line writes, or that is handed a path in the git directory count as
    code that may write there (#1203).

    Returns the kind of write seen, a key of `_GIT_DIR_WRITE_KINDS` or "init" for a `git
    init` (`_git_dir_write_reason`), or None for no write (#1286). A dict given as `coder`
    gets, for kind "code" from a program that spells the git directory, the program's name
    under "program", which the reason reads to state its form (#1629)."""
    if marked is None:
        marked = _line_commands(command, mark=True)
    marked = _launch_coprocs(marked)
    segments, substitutions = _split(command, True, {}, {})
    line = _LaunchLine(command, marked, segments, substitutions)
    writes = []
    for c in marked:
        words = c.words
        destinations, sources = _launch_git_dir_destinations(words)
        if words and (words[0] in _LAUNCH_NAVIGATION or _launch_sed_prints(c)):
            destinations = []
        prefixed = [w[len(_LAUNCH_WORK_TREE):] for w in c.prefix
                    if w.startswith(_LAUNCH_WORK_TREE)]
        writes.append((c, words, destinations + prefixed, sources,
                       [t for t, _ in _launch_redirects([c.raw])[0]] if not c.requoted else []))
    # A substitution in a string the shell reads again (`eval`, `bash -c`) is not among the
    # line's substitutions: when a command holds such a mark, any command that writes nothing,
    # changes no directory, and is not a place program (`_launch_place`) may have built it.
    seen, pending = list(segments), list(substitutions)
    while pending and len(seen) < 256:
        text = pending.pop()
        seen.append(text)
        pending += _split(text, True, {}, {})[1]
    visible = "\n".join(seen)
    hidden = any(_SUBSTITUTED in c.raw and c.raw not in visible for c in marked)
    line.opaque = line.opaque or hidden and any(
        words and not (destinations or targets or sources) and not _launch_place(c)
        and words[0] not in _LAUNCH_QUIET_BUILTINS
        for c, words, destinations, sources, targets in writes)
    cd_targets = [w for c in marked if c.words and c.words[0] in ("cd", "pushd")
                  for w in _launch_operands(list(c.words))[-1:]]
    in_git = any(line.git_path(w, True) for w in cd_targets)
    targets, _ = _launch_redirects(_launch_line_texts(command, marked, segments, substitutions))

    def written(word, inside=False):
        if line.git_path(word):
            return True
        return (in_git or inside) and not word.startswith(("/", "~"))

    def destination(word, unlexed=False):
        """Kind "destination" for the written word `word`; `coder` gets under "unread" the
        word the policy could not read and what it is (#1860, AC5): the destination (also
        a redirection target the policy could not lex, `unlexed`, on a line that changes
        into no such directory), or the `cd` target that makes a relative destination a
        path in the git directory. A word that spells the git directory was read, and is
        not named."""
        if coder is not None:
            own = line.git_path(word) or unlexed and not in_git
            unread = [(word, _GIT_DIR_UNREAD_DESTINATION)] if own else [
                (w, _GIT_DIR_UNREAD_CD) for w in cd_targets if line.git_path(w, True)]
            coder["unread"] = next(((w, what) for w, what in unread
                                    if not line.spells_git(w)), None)
        return "destination"

    for target, unread in targets:
        if written(target) or unread and line.mention:
            return destination(target, unread)
    # A startup file a shell or python runs is code the policy does not read (round 3 of
    # PR #1212).
    if line.mention and _launch_startup_file(command):
        return "script"
    written_names = None
    dirs = _launch_fd_dirs(marked)

    @functools.lru_cache(maxsize=None)
    def inert_programs():
        heredocs = {}
        return _launch_inert_programs(_split(command, False, heredocs, {})[0], heredocs)

    for c, words, destinations, sources, own_targets in writes:
        if not words:
            continue
        inside = any(line.git_path(w) for w in _launch_chdirs(c.prefix))
        for word in own_targets if inside else ():
            if written(word, True):
                return destination(word)
        for word in destinations:
            if written(word, inside):
                return destination(word)
        if _launch_git_init_writes(c, command):
            return "init"
        if any(line.git_path(w) or _LAUNCH_VARIABLE.search(w) for w in sources):
            return "link"
        name = os.path.basename(words[0])
        # A program the shell builds (`bash -c "$(cat f)" .git/config` runs `$(cat f)`, the
        # path left as its `$0`) runs code the policy cannot read, as does a python or shell
        # script that a variable names or the line writes: on a line that names the git
        # directory, they may write there; so may any script handed a path there (#1203).
        if line.mention and _LAUNCH_VARIABLE.search(words[0]):
            return "script"
        script = _launch_script_run(words, dirs) if name and name != "source" else None
        if written_names is None and (line.mention or script is not None):
            written_names = _launch_written_names(targets, marked)
        # A script the line writes, run by its own path or by `uv run`, is unread code too
        # (review of PR #1212).
        if line.mention and _launch_written_program(c, written_names):
            return "script"
        if script is not None:
            # An operand counts only on a line that names the git directory: a script
            # handed a substitution or a glob there could compute any path itself (review
            # of PR #1212).
            if line.mention and (_launch_unread_script(words, script, written_names)
                                 or any(_LAUNCH_GIT_DIR_CODE.search(w) or line.git_path(w)
                                        for w in list(words)[script + 1:])):
                return "script"
            continue
        # A shell reading standard input or a string `_split` could not read, `eval`,
        # `source`, and `.` (an empty program word) run code too (#1203).
        code = (name in _LAUNCH_CODE_PROGRAMS or name in _SHELLS
                or name in ("eval", "source") or not name and len(words) > 1
                or _LAUNCH_PYTHON.fullmatch(name)
                and _launch_python_mode(words, dirs) in ("code", "stdin"))
        # Code that joins string literals into `.git` (`"/r/.gi" + "t/config"`) names the
        # git directory however inert it is otherwise (#1203).
        if code and _launch_joined_git_dir(command):
            return "code"
        # Inert python names no `.git` and writes no file by a path it builds, so another
        # command naming the git directory makes it no write, unless a `cd` moved the line
        # there (`open('hooks/x', 'w')`) (#1161). Awk has no such check of its paths, so it
        # stays code here (review of PR #1201). A bare `python3 -` reading an inert program
        # from its heredoc is the same (#1204).
        if (code and not in_git and _LAUNCH_PYTHON.fullmatch(name)
                and (_launch_inert_interpreter(c) or c.raw in inert_programs())):
            code = False
        # On a line that can run none of its text (`_launch_git_dir_read_words`, #1860), the
        # text of inert awk and sed programs is data, and an awk is code only beside a word
        # the line still may not name (`_launch_git_dir_kept_word`) or a glob that may
        # match the git directory. Any other line is read whole.
        read = _launch_git_dir_read_words(command) if code and name in _LAUNCH_AWKS else None
        if read is not None:
            named = (_launch_git_dir_kept_word(read) is not None
                     or _launch_git_dir_glob(_launch_git_dir_read_text(read)))
        else:
            named = code and (_LAUNCH_GIT_DIR_CODE.search(command)
                              or _launch_git_dir_glob(_launch_git_dir_glob_text(command)))
        if named:
            if coder is not None:
                coder["program"] = None if in_git else name
            return "code"
    # A program that writes its operands, handed words the policy cannot read by a runner
    # (`xargs` appends them, `find -exec` and `xargs -I` fill a placeholder), on a line
    # that names the git directory or after a `cd` into it (#1892): the words may be the
    # content of a file of the git directory, a path in it. A reader fed the same words
    # reads them. This and the sed reading stand last, so every line the readings above
    # deny keeps its kind.
    for c, words, _, _, _ in writes:
        if not words or not (line.mention or in_git):
            continue
        appends, placeholders = _merged_slots(_run_time_slots(c.prefix), c.fed)
        if (os.path.basename(words[0]) in _LAUNCH_FED_WRITERS
                and (appends or any(p in w for p in placeholders for w in list(words)[1:]))):
            return "destination"
    # A sed whose script may write into the git directory (#1892).
    for c, words, _, _, _ in writes:
        if (words and os.path.basename(words[0]) in _LAUNCH_SED_PROGRAMS
                and not _launch_sed_prints(c)):
            inside = any(line.git_path(w) for w in _launch_chdirs(c.prefix))
            note = {}
            word = _launch_sed_write(c, line, in_git or inside,
                                     _launch_sed_sandboxed(c, command, marked, segments,
                                                           substitutions), note)
            if word is not None:
                kind = destination(word)
                # A script denied for a value the policy cannot read names the form
                # that passes (#1907).
                if coder is not None and note.get("sandbox"):
                    coder["unread"] = (word, _GIT_DIR_UNREAD_SED)
                return kind
    return None


# Two string literals joined by nothing, `+`, or `.` (python, awk, perl, ruby, node).
_LAUNCH_JOINED_STRINGS = re.compile(r"""(["'])[ \t]*[+.]?[ \t]*(["'])""")


def _launch_joined_git_dir(code):
    """Whether code names the git directory once its adjacent string literals are joined
    (`"/r/.gi" + "t/config"`, `".gi" "t"`, `".gi" . "t"`) more often than as typed (#1203):
    an interpreter builds the path the policy would deny spelled out."""
    joined = _LAUNCH_JOINED_STRINGS.sub("", code)
    return (joined != code and len(_LAUNCH_GIT_DIR_CODE.findall(joined))
            > len(_LAUNCH_GIT_DIR_CODE.findall(code)))


def _launch_git_dir_glob(code):
    """Whether code names a glob that may match the git directory (`.gi[t]/config`, `.g*`):
    a program that expands it writes there as surely as one that spells `.git` (review of
    PR #1101). A word between quotes, spaces, slashes, and punctuation counts when it holds
    a glob character and matches `.git` (`_launch_glob_names`)."""
    return any(_LAUNCH_GLOB_CHARS.search(word) and _launch_glob_names(word, ".git")
               for word in re.findall(r"[^\s'\"/,();=+%]+", code))


# What may stand between two commands of a line whose inert program text is data to the
# glob reading (`_launch_git_dir_glob_text`): a newline, a pipe, or a list operator.
_LAUNCH_DATA_LINE_JOINS = frozenset({"", "|", "|&", ";", "&&", "||"})
_LAUNCH_AWKS = ("awk", "gawk", "mawk", "nawk")


def _launch_git_dir_glob_text(command):
    """The text of the line `command` whose words `_launch_git_dir_glob` reads as globs
    (#1860, the template ADR 0070 amendment of 2026-12-25): the whole line, but for a line
    that can run none of its own text, where the program of an inert awk and each script
    of a sed that runs, reads, and writes nothing are data, and `.*` in a pattern is no
    `.g*`.

    Such a line is made only of commands typed as its own segments, in literal words
    (`_launch_literal_words`: no expansion, glob, redirection, or quote but a whole
    single-quoted word), with no prefix, joined by `_LAUNCH_DATA_LINE_JOINS`, and each is:

    - an inert awk (`_launch_inert_interpreter`), whose output only the terminal or text
      programs read (`_launch_typed_texts`): its program word is data;
    - a bare `sed` with the same output, whose options are those of `_launch_inert_sed` and
      whose scripts are single-quoted and pass `_launch_sed_inert`: its scripts are data
      (the command test alone refuses a script for its `*`, which is the data here);
    - a text program (`_LAUNCH_TEXT_PROGRAMS`, an ordering `sort` or `uniq`), which runs no
      word.

    Every other word of such a line stays read, a file operand included, and any other
    line is returned whole: a shell, a script, a runner, an assignment, a substitution, or
    a subshell may run or rebuild the line's own text."""
    read = _launch_git_dir_read_words(command)
    return command if read is None else _launch_git_dir_read_text(read)


def _launch_git_dir_read_text(read):
    """The words `read` (`_launch_git_dir_read_words`) as one text, a command on a line."""
    return "\n".join(" ".join(words) for words in read)


def _launch_git_dir_read_words(command):
    """The words of each command of the line `command` that are no data, when the line can
    run none of its own text (`_launch_git_dir_glob_text` says which line that is), else
    None. On such a line an awk is inert, so it is no code that may write the paths the
    line names (template ADR 0070, Classes added with ticket 104.2)."""
    segments, substitutions = _split(command, False, {}, {})
    if substitutions or not segments:
        return None
    start, gaps = 0, []
    for segment in segments:
        found = command.find(segment, start)
        if found < 0:
            return None
        gaps.append(command[start:found].strip(" \t\n"))
        start = found + len(segment)
    if (gaps[0] or command[start:].strip(" \t\n")
            or any(gap not in _LAUNCH_DATA_LINE_JOINS for gap in gaps[1:])):
        return None
    commands = _line_commands(command)
    if sorted(c.raw for c in commands) != sorted(segments):
        return None
    typed = _launch_typed_texts(command)
    read = []
    for c in commands:
        words = list(c.words)
        if _launch_unittest_run(c, words):
            read.append(words)
            continue
        literal = _launch_literal_words(c.raw)
        if (not words or c.prefix or c.requoted
                or words != ([text for text, _ in literal] if literal is not None
                             else _launch_reader_words(c.raw))):
            return None
        if literal is None:
            # Typed with a double-quoted word: a text program only, never an awk or a sed.
            if words[0] in _LAUNCH_TEXT_SUBCOMMANDS or not _launch_text_only(words):
                return None
            data = _launch_grep_pattern(words)
        elif words[0] in _LAUNCH_AWKS:
            # The program's place, as `_launch_inert_awk` finds it: after a leading `-F`.
            k = 1
            if len(words) > 1 and words[k].startswith("-F"):
                k += 1 if len(words[k]) > 2 else 2
            if not (_launch_inert_interpreter(c, typed)
                    or _launch_awk_one_pattern(c, words, literal, k, typed)):
                return None
            data = {k}
        elif words[0] == "sed":
            data = _launch_sed_scripts(words)
            # In place, BSD sed takes the word after `-i` for a suffix, and its script is
            # then a word read here as a file: one that names the git directory may be a
            # `w` into it, so the line is read whole (review of PR #1891).
            in_place = any(word in ("-i", "--in-place") for word in words[1:])
            if (c.raw not in typed or not data or max(data) >= len(words)
                    or not _launch_sed_options_first(words, data)
                    or in_place and any(_LAUNCH_GIT_DIR_CODE.search(word)
                                        for i, word in enumerate(words) if i not in data)
                    or not all(literal[i][1] and _launch_sed_inert(words[i]) for i in data)
                    or not _launch_inert_sed(["p" if i in data else w
                                              for i, w in enumerate(words)])):
                return None
        elif words[0] in _LAUNCH_TEXT_SUBCOMMANDS or not _launch_text_only(words):
            return None
        else:
            data = _launch_grep_pattern(words)
        read.append([w for i, w in enumerate(words) if i not in data])
    return read


# An awk program that is one regular expression and nothing else (#1860): `/`, then
# characters that are no unescaped `/` and no newline, then `/`. Awk reads it as that one
# pattern, which prints the lines it matches, or as a syntax error: it runs no command and
# writes no file, and a `|` in it is an alternation, which `_LAUNCH_AWK_RUNS` takes for a pipe.
_LAUNCH_AWK_PATTERN = re.compile(r"[ \t]*/(?:\\.|[^/\\\n])+/[ \t]*")
_LAUNCH_STDERR_JOIN = "2>&1"


def _launch_awk_one_pattern(c, words, literal, k, typed):
    """Whether the awk `c`, which `_launch_inert_awk` refuses, is inert to the git-directory
    rule (template ADR 0070, Classes added with ticket 104.2): every condition of that test
    holds (the line types the command, `typed`; its words `words` are the literal words
    `literal`, with no prefix, which the caller checked; the word at the program's place `k`
    is one single-quoted literal; no word from there on starts with `-`, nor does a
    separate `-F` value), but the program is a `_LAUNCH_AWK_PATTERN` instead of a text
    `_LAUNCH_AWK_RUNS` does not match."""
    return (c.raw in typed and k < len(words) and literal[k][1]
            and not any(word.startswith("-") for word in words[k:])
            and not (k == 3 and words[2][:1] == "-")
            and _LAUNCH_AWK_PATTERN.fullmatch(words[k]) is not None)


def _launch_unittest_run(c, words):
    """Whether the command `c`, of words `words`, is a bare `python3 -m unittest` run typed
    in literal words (`_launch_literal_words`), with no prefix and no redirection but a
    last `2>&1` (#1860): a program the shell hands none of the line's other words, so it
    may stand on a line that can run none of its text (`_launch_git_dir_read_words`). Its
    words all stay read."""
    raw, last = c.raw.rstrip(" \t"), []
    if words[-1:] == [_LAUNCH_STDERR_JOIN] and raw.endswith((" " + _LAUNCH_STDERR_JOIN,
                                                             "\t" + _LAUNCH_STDERR_JOIN)):
        raw, last = raw[:-len(_LAUNCH_STDERR_JOIN)], [_LAUNCH_STDERR_JOIN]
    if (c.prefix or c.requoted or len(words) < 3 or "/" in words[0]
            or not _LAUNCH_PYTHON.fullmatch(words[0]) or words[1:3] != ["-m", "unittest"]):
        return False
    literal = _launch_literal_words(raw)
    return literal is not None and [text for text, _ in literal] + last == words


# One word of a text program on a line that can run none of its text: a literal word
# (`_LAUNCH_LITERAL_WORD`), or a whole double-quoted word in which the shell expands and
# escapes nothing: no `$`, backtick, or `!`, and no backslash but one that bash keeps as
# typed, before a character other than `$`, a backtick, `"`, `\`, `!`, or a newline (`\.`).
_LAUNCH_READER_WORD = re.compile(
    r"""[ \t]*(?:'([^']*)'|"((?:[^"$`\\!]|\\[^"$`\\!\n])*)"|([A-Za-z0-9_./:,=+%@-]+))"""
    r"""(?=[ \t]|\Z)""")
_LAUNCH_GREPS = frozenset({"grep", "egrep", "fgrep"})


def _launch_reader_words(raw):
    """The words of the simple command text `raw` when every word is a `_LAUNCH_READER_WORD`,
    else None: the shell runs exactly these words."""
    words, i = [], 0
    while raw[i:].strip(" \t"):
        match = _LAUNCH_READER_WORD.match(raw, i)
        if not match:
            return None
        words.append(next(group for group in match.groups() if group is not None))
        i = match.end()
    return words


def _launch_grep_pattern(words):
    """The index of the pattern argument of a grep, as a set, empty when the command is no
    `grep`, `egrep`, or `fgrep` or the policy cannot place its pattern (#1860): the first
    word after options that take no value (a cluster of short options with none of
    `_LAUNCH_GREP_ARGUMENT`, a long option of `_LAUNCH_GREP_FLAGS`), when no later word
    starts with `-` (`-e`, `-f`, or an option the policy does not know may stand there). A
    grep runs no word and writes no file, so its pattern is data."""
    if words[0] not in _LAUNCH_GREPS:
        return frozenset()
    k = 1
    while k < len(words) and words[k].startswith("-"):
        word = words[k]
        if word.startswith("--"):
            if word not in _LAUNCH_GREP_FLAGS:
                return frozenset()
        elif not word[1:].isalpha() or set(word[1:]) & _LAUNCH_GREP_ARGUMENT:
            return frozenset()
        k += 1
    if k >= len(words) or any(word.startswith("-") for word in words[k + 1:]):
        return frozenset()
    return frozenset({k})


def _launch_git_dir_kept_word(read):
    """The first of the words `read` (`_launch_git_dir_read_words`) that a line of readers
    may not name beside an awk, or None: one that names the git directory
    (`_LAUNCH_GIT_DIR_CODE`) and is a git configuration file (`_launch_config_file`) or a
    hooks path (`_LAUNCH_HOOKS_PATH`), which `test_an_inert_awk_keeps_the_git_directory_
    check` pins as denied. Any other path of the git directory is a file such a line
    reads."""
    for words in read:
        for word in words:
            if _LAUNCH_GIT_DIR_CODE.search(word) and (
                    _launch_config_file(word)
                    or any(_LAUNCH_HOOKS_PATH.search(form)
                           for form in _launch_path_forms(word))):
                return word
    return None


# The rest of the path word after the git directory's name, to the next quote, space,
# separator, or bracket, for the word a code deny names (#1629).
_LAUNCH_GIT_DIR_CODE_REST = re.compile(r"[^\s'\"`\\;,()\[\]{}<>|&$]*")


def _launch_git_dir_code_word(command):
    """The word that made a line of inline code name the git directory, as `_launch_git_dir_
    writes` reads it for kind "code" (#1629), and how the code builds it, or None: `.git`
    with ", joined from string literals" for literals that join into it (#1203), the
    spelled word with the rest of its path (`.git/`, `--git-dir`) and "", or a glob word
    that may match it with ", a glob that may match `.git`". The word is cut at 80
    characters."""
    if _launch_joined_git_dir(command):
        return ".git", ", joined from string literals"
    # On a line that can run none of its text, the word is one the rule still reads there,
    # never the data (`_launch_git_dir_read_words`, #1860).
    read = _launch_git_dir_read_words(command)
    kept = _launch_git_dir_kept_word(read) if read is not None else None
    text = command if read is None else kept if kept is not None else ""
    match = _LAUNCH_GIT_DIR_CODE.search(text)
    if match:
        word = match.group() + _LAUNCH_GIT_DIR_CODE_REST.match(text, match.end()).group()
        return word[:80], ""
    for word in re.findall(r"[^\s'\"/,();=+%]+", _launch_git_dir_glob_text(command)):
        if _LAUNCH_GLOB_CHARS.search(word) and _launch_glob_names(word, ".git"):
            return word[:80], ", a glob that may match `.git`"
    return None


# A python program read from a quoted heredoc whose strings are data (#1036): it imports only
# these modules, and loads only these builtins, the names it binds itself (never a builtin's
# name or a dunder), and these attributes. None of them runs a program, imports a module, or
# leads to one that does (`pathlib.os`, `sys.modules`, `__import__`, `getattr` are out), so
# such a program can start no role. It names files only by literals (`_LAUNCH_INERT_PATH_CALLS`):
# no glob, directory listing, or path join, so no path is built where the checks cannot read
# it (review of PR #1101).
_LAUNCH_INERT_MODULES = frozenset({
    "re", "json", "pathlib", "textwrap", "difflib", "itertools", "fnmatch", "shlex", "sys"})
_LAUNCH_INERT_BUILTINS = frozenset({
    "open", "print", "len", "str", "int", "float", "bool", "bytes", "list", "dict", "set",
    "tuple", "frozenset", "sorted", "reversed", "enumerate", "range", "zip", "min", "max", "sum",
    "any", "all", "abs", "round", "isinstance", "repr", "chr", "ord", "map", "filter", "next",
    "iter", "Exception", "ValueError", "KeyError", "IndexError", "AssertionError",
    "RuntimeError", "SystemExit"})
_LAUNCH_INERT_ATTRIBUTES = frozenset({
    # str, bytes, list, dict, set, and file methods
    "read", "readline", "readlines", "write", "writelines", "close", "replace", "split",
    "rsplit", "splitlines", "join", "strip", "lstrip", "rstrip", "startswith", "endswith",
    "find", "rfind", "index", "rindex", "count", "format", "lower", "upper", "title",
    "capitalize", "partition", "rpartition", "encode", "decode", "ljust", "rjust", "center",
    "zfill", "expandtabs", "isdigit", "isalpha", "isalnum", "isspace", "isupper", "islower",
    "append", "extend", "insert", "pop", "remove", "clear", "sort", "reverse", "copy", "get",
    "items", "keys", "values", "update", "setdefault", "add", "discard", "union",
    "intersection", "difference",
    # re, json, textwrap, difflib, itertools, fnmatch, shlex
    "sub", "subn", "search", "match", "fullmatch", "findall", "finditer", "compile", "escape",
    "group", "groups", "groupdict", "start", "end", "span", "IGNORECASE", "MULTILINE",
    "DOTALL", "VERBOSE", "I", "M", "S", "X", "loads", "dumps", "load", "dump", "dedent",
    "indent", "fill", "wrap", "shorten", "unified_diff", "ndiff", "context_diff", "chain",
    "islice", "groupby", "fnmatch", "quote",
    # pathlib
    "Path", "PurePath", "read_text", "write_text", "read_bytes", "write_bytes", "exists",
    "is_file", "is_dir", "parent", "parents", "name", "stem", "suffix", "mkdir", "open",
    "parts", "as_posix",
    # sys: the standard streams, the arguments, and exit; never `modules` or `path` (#1161)
    "stdin", "stdout", "stderr", "argv", "exit"})
# The names and attributes of an inert program that take a path: each is called where it is
# loaded, with only literal arguments that name no launcher (`_launch_inert_path_call`). A
# `replace` with two arguments or more is `str.replace`, and a `copy` with none copies a list,
# a dict, or a set; `Path.replace(target)` and `Path.copy(target)` take one (#1101 review).
_LAUNCH_INERT_PATH_CALLS = frozenset({"open", "Path", "PurePath", "replace", "copy"})
_LAUNCH_PYTHON_BUILTINS = frozenset(dir(builtins))
# A string an inert program may not hold: a git or gh configuration file, the git directory
# (`_LAUNCH_GIT_DIR_CODE`), or the hooks key, which a write could use to run any program.
_LAUNCH_INERT_CONFIG = re.compile(r"gitconfig|git/+config|gh/+(?:config|hosts)\.yml|hookspath",
                                  re.IGNORECASE)


def _launch_inert_python(code):
    """Whether a python program can start no role, so the strings it holds are data (#1036).

    The program parses, imports only `_LAUNCH_INERT_MODULES` (no relative or star import),
    and loads only `_LAUNCH_INERT_BUILTINS`, the names it binds, and
    `_LAUNCH_INERT_ATTRIBUTES` (a name imported from a module counts as an attribute). It
    binds no builtin's name and no dunder, so a name read before its binding cannot reach
    the builtin (`f = open; open = 1`). No string of it is the launcher's path by itself (a
    file it could copy, `open('scripts/agent_launch.py')`), names a git or gh configuration
    file or the hooks key, or names the git directory outside a literal it only reads
    (`_launch_python_read_literals`, #1629). A coding declaration (`# coding: utf-7`) keeps
    it out: python would decode the program otherwise than the check reads it.

    Every path it opens is a literal those checks read (review of PR #1101): each name or
    attribute of `_LAUNCH_INERT_PATH_CALLS` is called where it is loaded, with only literal
    arguments, none naming the launcher (reading it is copying it); it renames no import
    (`as`) and divides nothing (`Path('.') / name`). So a path built from pieces, split from
    a string, joined, globbed, or listed keeps the program out. The check rests on the
    standard library: `python3 -` puts the current directory first on `sys.path`."""
    if re.search(r"coding[:=]", "\n".join(code.split("\n")[:2])):
        return False
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    calls = {id(node.func): node for node in ast.walk(tree) if isinstance(node, ast.Call)}
    reads = _launch_python_read_literals(tree, calls)
    bound, loads = set(), []
    for node in ast.walk(tree):
        if isinstance(node, ast.Div):
            return False
        name = node.id if isinstance(node, ast.Name) else getattr(node, "attr", None)
        if (isinstance(node, (ast.Name, ast.Attribute)) and name in _LAUNCH_INERT_PATH_CALLS
                and not _launch_inert_path_call(name, calls.get(id(node)))):
            return False
        if isinstance(node, ast.alias) and node.asname:
            return False
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
                names = []
            else:
                modules = [node.module] if not node.level else [None]
                names = [alias.name for alias in node.names]
            if (any(m not in _LAUNCH_INERT_MODULES for m in modules)
                    or any(n not in _LAUNCH_INERT_ATTRIBUTES for n in names)):
                return False
            bound.update(alias.asname or alias.name for alias in node.names)
        elif isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                loads.append(node.id)
            else:
                bound.add(node.id)
        elif isinstance(node, ast.Attribute):
            if node.attr not in _LAUNCH_INERT_ATTRIBUTES:
                return False
        elif isinstance(node, ast.Constant):
            value = node.value
            if isinstance(value, bytes):
                value = value.decode("latin-1")
            # The git directory may be named only where a literal is read
            # (`_launch_python_read_literals`, #1204, #1629): reading `.git/agents/` writes
            # nothing there.
            if isinstance(value, str) and (
                    _LAUNCH_NAME.search(value) and not re.search(r"\s", value.strip())
                    or any(_LAUNCH_INERT_CONFIG.search(form)
                           or id(node) not in reads and _LAUNCH_GIT_DIR_CODE.search(form)
                           for form in _launch_path_forms(value))):
                return False
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(getattr(node, "name", None), str):
            bound.add(node.name)  # a def, a class, an `except ... as`, a match capture
        if isinstance(getattr(node, "rest", None), str):
            bound.add(node.rest)  # a match mapping's `**rest`
    if any(name in _LAUNCH_PYTHON_BUILTINS or name.startswith("__") for name in bound):
        return False
    return all(name in bound or name in _LAUNCH_INERT_BUILTINS for name in loads)


# The pathlib methods that only read the file of a path (#1629), and the comparisons whose
# operands only meet in a bool (`in`, `not in`, `==`, `!=`).
_LAUNCH_PY_PATH_READS = frozenset({"read_text", "read_bytes"})
_LAUNCH_PY_READ_COMPARES = (ast.In, ast.NotIn, ast.Eq, ast.NotEq)


def _launch_python_read_literals(tree, calls):
    """The ids of the literals a python program only reads (#1204, #1629), which may name
    the git directory in an inert program (`_launch_inert_python`): the path a read-only
    `open` reads (`_launch_python_read_open`), the one literal of a `Path` or `PurePath` call
    (by name or as `pathlib.Path`) whose result is at once the receiver of a called
    `read_text` or `read_bytes`, and an operand of a comparison that holds only `in`, `not
    in`, `==`, or `!=`, whose value goes no further than the bool it yields. A literal in any
    other place, a path kept in a name, and a path call with a keyword or a second argument
    stay out, so every path an inert program may write is still a literal the check
    reads."""
    reads = {id(node.args[0]) for node in calls.values() if _launch_python_read_open(node)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and all(
                isinstance(op, _LAUNCH_PY_READ_COMPARES) for op in node.ops):
            reads.update(id(operand) for operand in [node.left, *node.comparators]
                         if isinstance(operand, ast.Constant))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in _LAUNCH_PY_PATH_READS
                and isinstance(node.func.value, ast.Call)):
            path = node.func.value
            name = (path.func.id if isinstance(path.func, ast.Name)
                    else path.func.attr if isinstance(path.func, ast.Attribute)
                    and isinstance(path.func.value, ast.Name)
                    and path.func.value.id == "pathlib" else None)
            if (name in ("Path", "PurePath") and len(path.args) == 1 and not path.keywords
                    and isinstance(path.args[0], ast.Constant)):
                reads.add(id(path.args[0]))
    return reads


def _launch_python_read_open(call):
    """Whether a call is the builtin `open` reading one literal file (#1204): a constant path,
    a constant mode that cannot write (`_launch_python_write_mode`) or none, and no keyword
    but a constant `mode`, `encoding`, `errors`, or `newline`."""
    if not (isinstance(call.func, ast.Name) and call.func.id == "open" and call.args
            and len(call.args) <= 2 and isinstance(call.args[0], ast.Constant)):
        return False
    keywords = {keyword.arg: keyword.value for keyword in call.keywords}
    if not (set(keywords) <= {"mode", "encoding", "errors", "newline"}
            and all(isinstance(value, ast.Constant) for value in keywords.values())):
        return False
    mode = call.args[1] if len(call.args) > 1 else keywords.get("mode")
    return not _launch_python_write_mode(mode)


def _launch_inert_path_call(name, call):
    """Whether a load of a name or attribute that may take a path (`_LAUNCH_INERT_PATH_CALLS`)
    is a call an inert program may make (review of PR #1101): it is called where it is
    loaded, and, unless it is `str.replace` (two arguments or more) or a container's `copy`
    (none), every argument is a literal, and none names the launcher."""
    if call is None:
        return False
    arguments = list(call.args) + [keyword.value for keyword in call.keywords]
    if any(keyword.arg is None for keyword in call.keywords):
        return False
    if (name == "replace" and len(call.args) >= 2 and not call.keywords
            and not any(isinstance(a, ast.Starred) for a in call.args)
            or name == "copy" and not arguments):
        return True
    for argument in arguments:
        if not isinstance(argument, ast.Constant):
            return False
        value = argument.value
        if isinstance(value, bytes):
            value = value.decode("latin-1")
        if isinstance(value, str) and _LAUNCH_NAME.search(value):
            return False
    return True


def _launch_inert_programs(segments, heredocs):
    """The segments of a line that run a bare python on the program of their one heredoc,
    when that program can start no role (`_launch_inert_python`, #1036).

    The segment is `python3 - [args]` with no option (`-x` would skip the first line of the
    program, which the check reads) and no input redirection beside the heredoc (a later
    `< file`, `<&3`, or `<<<` would replace it). The heredoc is quoted, or its body holds
    nothing bash expands or removes (`$`, a backtick, a backslash), so the program python
    reads is the text _split read."""
    programs = set()
    for index, segment in enumerate(segments):
        bodies = heredocs.get(index) or []
        if len(bodies) != 1 or bodies[0] is None:
            continue
        lexed = _lex(segment)
        if not lexed:
            continue
        words = [word for word, _, _, _ in lexed]
        inputs = [(word, shape) for word, _, shape, _ in lexed if "<" in shape]
        if not (_LAUNCH_PYTHON.fullmatch(words[0]) and words[1:2] == ["-"]
                and len(inputs) == 1 and inputs[0][1].startswith("<<")
                and not inputs[0][1].startswith("<<<")):
            continue
        quoted = inputs[0][0] != inputs[0][1]
        if not quoted and re.search(r"[$`\\]", bodies[0]):
            continue
        if _launch_inert_python(bodies[0]):
            programs.add(segment)
    return programs


# The names that open or make a path in python (#1129): the builtin and `os` or `io` `open`,
# and the pathlib constructors. A path method of `_LAUNCH_PY_PATH_WRITES` writes, as does a
# `rename`, `replace`, or `copy` given one argument (two or more is `str.replace`).
_LAUNCH_PY_PATHS = frozenset({"Path", "PurePath", "PosixPath", "PurePosixPath"})
_LAUNCH_PY_OPEN_MODULES = frozenset({"os", "io", "codecs"})
_LAUNCH_PY_PATH_WRITES = frozenset({
    "write_text", "write_bytes", "touch", "mkdir", "symlink_to", "hardlink_to", "chmod",
    "unlink", "rmdir"})
_LAUNCH_PY_PATH_MOVES = frozenset({"rename", "replace", "copy", "move"})


def _launch_python_heredocs(segments, heredocs):
    """The programs a python reads from the one heredoc of its segment (#1129): the
    segment runs a python, by name or path, with no script word before its options end
    (`python3`, `python3 -`, `python3 -u -`), so the heredoc is its program."""
    for index, segment in enumerate(segments):
        bodies = heredocs.get(index) or []
        if len(bodies) != 1 or bodies[0] is None:
            continue
        words = [word for word, _, _, _ in _lex(segment)]
        if (words and _LAUNCH_PYTHON.fullmatch(os.path.basename(words[0]))
                and all(word.startswith("-") for word in words[1:2])):
            yield bodies[0]


def _launch_python_strings(tree):
    """A folder of the strings a python program builds from literals (#1129): a literal
    (its escapes decoded), an f-string, `+`, `%`, `.format`, `chr`, `str.join`,
    `os.path.join`, a pathlib constructor or `/`, and a name bound once, to such a string.
    The folder returns None for any other expression."""
    stores = collections.Counter(
        node.id for node in ast.walk(tree)
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load))
    names = {}

    def fold(node, depth=0):
        if depth > 50:
            return None
        again = functools.partial(fold, depth=depth + 1)
        if isinstance(node, ast.Constant):
            value = node.value
            if isinstance(value, bytes):
                return value.decode("latin-1")
            return value if isinstance(value, (str, int)) and not isinstance(value, bool) else None
        if isinstance(node, ast.Name):
            return names.get(node.id)
        if isinstance(node, (ast.Tuple, ast.List)):
            items = [again(item) for item in node.elts]
            return None if None in items else tuple(items)
        if isinstance(node, ast.JoinedStr):
            parts = [again(part.value if isinstance(part, ast.FormattedValue) else part)
                     for part in node.values]
            return None if None in parts else "".join(map(str, parts))
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod, ast.Div)):
            left, right = again(node.left), again(node.right)
            if not isinstance(left, str) or right is None:
                return None
            if isinstance(node.op, ast.Div):
                return posixpath.join(left, str(right))
            try:
                return left + right if isinstance(node.op, ast.Add) else left % right
            except (TypeError, ValueError, KeyError):
                return None
        if isinstance(node, ast.Call) and not node.keywords:
            arguments = [again(argument) for argument in node.args]
            if None in arguments:
                return None
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            owner = again(func.value) if isinstance(func, ast.Attribute) else None
            if name == "chr" and len(arguments) == 1 and isinstance(arguments[0], int):
                return chr(arguments[0]) if 0 <= arguments[0] < 0x110000 else None
            if name == "format" and isinstance(owner, str):
                try:
                    return owner.format(*arguments)
                except (IndexError, KeyError, ValueError):
                    return None
            if name == "join" and isinstance(owner, str) and len(arguments) == 1:
                return owner.join(map(str, arguments[0])) if isinstance(
                    arguments[0], tuple) else None
            if (name == "join" or name in _LAUNCH_PY_PATHS) and arguments and all(
                    isinstance(argument, str) for argument in arguments):
                return posixpath.join(*arguments)
        return None

    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and stores[node.targets[0].id] == 1):
            value = fold(node.value)
            if isinstance(value, str):
                names[node.targets[0].id] = value
    return fold, names


def _launch_python_literal(node, names):
    """Whether a python path expression is a literal the line spells (#1129): a string, or
    a name bound once to one."""
    return (isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes))
            or isinstance(node, ast.Name) and node.id in names)


def _launch_python_unread_writes(code):
    """What a python program hides from the line (#1129, #1105): "start" when it holds the
    launcher's path in a form the line does not spell, "python" when it writes to a path
    the policy cannot read from the line, else None. The launcher's path comes first, so a
    program that does both is a copy of the launcher (#1321).

    An `open` with a mode that writes (`w`, `a`, `x`, `+`, or one not a literal), or any
    `os.open`, on a path that is not a literal (`_launch_python_literal`) writes where no
    check of the line reads: an f-string, `.format`, `%`, `os.path.join`, or a joined name.
    So does a program that writes through a path method (`_LAUNCH_PY_PATH_WRITES`, or a move
    with one argument) and builds a pathlib path from anything but literals, or with `/`.
    A string it builds that names the launcher as a path by itself
    (`_launch_python_strings`: an escape, a concatenation, `chr`) is a copy of the launcher
    the line hides. A program that does not parse is left to the other checks."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    fold, names = _launch_python_strings(tree)
    unread_open = path_writes = built_path = False
    for node in ast.walk(tree):
        value = fold(node) if isinstance(node, ast.expr) else None
        if (isinstance(value, str) and _LAUNCH_NAME.search(value)
                and not re.search(r"\s", value.strip())):
            return "start"
        if not isinstance(node, (ast.Call, ast.BinOp)):
            continue
        if isinstance(node, ast.BinOp):
            built_path = built_path or isinstance(node.op, ast.Div) and any(
                isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", None))
                in _LAUNCH_PY_PATHS for n in ast.walk(node))
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        module = func.value.id if (isinstance(func, ast.Attribute)
                                   and isinstance(func.value, ast.Name)) else None
        keywords = {keyword.arg: keyword.value for keyword in node.keywords}
        if name == "open" and (isinstance(func, ast.Name) or module in _LAUNCH_PY_OPEN_MODULES):
            path = node.args[0] if node.args else keywords.get("file", keywords.get("path"))
            mode = node.args[1] if len(node.args) > 1 else keywords.get("mode")
            if ((module == "os" or _launch_python_write_mode(mode))
                    and not (path is not None and _launch_python_literal(path, names))):
                unread_open = True
        elif name in _LAUNCH_PY_PATHS:
            built_path = built_path or any(
                not _launch_python_literal(argument, names)
                for argument in itertools.chain(node.args, keywords.values()))
        elif isinstance(func, ast.Attribute) and (
                name in _LAUNCH_PY_PATH_WRITES
                or name in _LAUNCH_PY_PATH_MOVES and len(node.args) == 1
                or name == "open" and _launch_python_write_mode(
                    node.args[0] if node.args else keywords.get("mode"))):
            path_writes = True
    return "python" if unread_open or path_writes and built_path else None


def _launch_python_write_mode(mode):
    """Whether an `open` mode expression may write (#1129): given, and not a literal
    without `w`, `a`, `x`, or `+`."""
    return mode is not None and not (isinstance(mode, ast.Constant)
                                     and isinstance(mode.value, str)
                                     and not re.search(r"[wax+]", mode.value))


# The options an inert sed may take (#1204): none reads a script file, keeps a backup copy
# (`-i.bak`), or runs a program; `-i` and `--in-place` only as themselves.
_LAUNCH_SED_INERT_OPTIONS = frozenset({
    "-i", "--in-place", "--", "-n", "--quiet", "--silent", "-E", "-r", "--regexp-extended",
    "-s", "--separate", "-u", "--unbuffered", "-z", "--null-data", "-e", "--expression"})
_LAUNCH_SED_INERT_CLUSTER = re.compile(r"-[nEsuzr]+")


def _launch_inert_sed(words):
    """Whether a command is a bare `sed` whose scripts run, read, and write nothing
    (`_launch_sed_inert`, #1204), so the text of its scripts is data: each script is given
    with `-e`, `--expression`, or as the first operand (never `-f`), every option is one of
    `_LAUNCH_SED_INERT_OPTIONS` or a cluster of `nEsuzr`, and no word holds an expansion or
    a glob. Such a sed prints its input, edited, or with `-i` writes it back to the files it
    names, and keeps no copy of them.

    No word from its first operand on starts with `-` (`_launch_sed_options_first`,
    #1892): GNU sed reads an option wherever it stands, so in `sed -n 1p f
    --expression='1e ...'` the script it runs is the later option, which this test reads
    as an option and not as a script, and `1p` is a file."""
    words = list(words)
    if (len(words) < 2 or words[0] != "sed"
            or any(_LAUNCH_UNREAD_WORD.search(w) for w in words[1:])):
        return False
    scripts = _launch_sed_scripts(words)
    if (not scripts or max(scripts) >= len(words)
            or not _launch_sed_options_first(words, scripts)):
        return False
    for index, word in enumerate(words[1:], 1):
        if index in scripts or not word.startswith("-") or word == "-":
            continue
        if not (word in _LAUNCH_SED_INERT_OPTIONS or word.startswith("--expression=")
                or _LAUNCH_SED_INERT_CLUSTER.fullmatch(word)):
            return False
    return all(_launch_sed_inert(words[i].partition("=")[2]
                                 if words[i].startswith("--expression=") else words[i])
               for i in scripts)


def _launch_sed_in_place(words):
    """Whether an inert sed (`_launch_inert_sed`) edits its files in place (#1204)."""
    return _launch_inert_sed(words) and any(w in ("-i", "--in-place") for w in words[1:])


def _launch_sed_files(words):
    """The files an inert sed reads, or edits in place with `-i` (#1204): its words that are
    neither options nor scripts."""
    words = list(words)
    scripts = _launch_sed_scripts(words)
    return [w for i, w in enumerate(words[1:], 1)
            if i not in scripts and (not w.startswith("-") or w == "-")]


# Ordinary commands that may stand on a text line beside text naming the launcher (#1204):
# they run no word of the line. `git add` stages the paths it names, and a python running one
# of these repository scripts by its path checks the branch and runs only git.
_LAUNCH_BYSTANDER_SCRIPTS = frozenset({"scripts/pr_checks.py"})
_LAUNCH_GIT_ADD_OPTIONS = frozenset({
    "-A", "--all", "-u", "--update", "-N", "--intent-to-add", "-f", "--force", "-v",
    "--verbose", "-n", "--dry-run", "--"})
# A file a line with a bystander script may not write: python code (a module the script
# imports, a `.pth` file), anything under a `scripts` directory, or a path the shell expands.
_LAUNCH_BYSTANDER_WRITE = re.compile(r"\.py[cdiw]?$|\.pth$|(?:^|/)scripts(?:/|$)|__pycache__",
                                     re.IGNORECASE)
_LAUNCH_PY_WRITE_ATTRIBUTES = frozenset({
    "write", "writelines", "write_text", "write_bytes", "mkdir", "open", "touch"})


def _launch_git_add_of_launcher(words):
    """Whether `words` are `git add` of literal paths, one or more of which name the launcher
    file, with no option but `--` (#1204, AC1): staging the launcher runs no word of the
    line. No word holds an expansion or a glob, abbreviates a launcher subcommand, or holds
    the launcher and a subcommand in one word."""
    if len(words) < 3 or words[0] != "git" or words[1] != "add":
        return False
    paths = words[2:]
    if paths[0] == "--":
        paths = paths[1:]
    return bool(paths) and any(_launch_names(w) for w in paths) and not any(
        w.startswith("-") or _LAUNCH_UNREAD_WORD.search(w) or _LAUNCH_SUBCOMMAND_WORD.search(w)
        or _launch_subcommand_word(paths, i) or not _launch_names(w) and _LAUNCH_NAME.search(w)
        for i, w in enumerate(paths))


def _launch_bystander(words):
    """Whether a command is an ordinary bystander (#1204): `git add` with literal paths and
    only the options of `_LAUNCH_GIT_ADD_OPTIONS`, `git add` of the launcher file itself
    (`_launch_git_add_of_launcher`), or a bare python running a script of
    `_LAUNCH_BYSTANDER_SCRIPTS` by that path, with no option before it. Otherwise no word
    names the launcher or a launcher subcommand (or an abbreviation of one), and none holds
    an expansion or a glob."""
    words = list(words)
    if _launch_git_add_of_launcher(words):
        return True
    if len(words) < 2 or any(_LAUNCH_UNREAD_WORD.search(w) or _LAUNCH_NAME.search(w)
                             or _launch_subcommand_word(words, i) or _launch_start_word(words, i)
                             for i, w in enumerate(words)):
        return False
    if words[0] == "git":
        return words[1] == "add" and all(
            w in _LAUNCH_GIT_ADD_OPTIONS or not w.startswith("-") for w in words[2:])
    return bool(_LAUNCH_PYTHON.fullmatch(words[0])) and words[1] in _LAUNCH_BYSTANDER_SCRIPTS


def _launch_python_read_only(code):
    """Whether a python program writes no file (#1204): every builtin `open` reads one
    literal file (`_launch_python_read_open`), and it calls no method that writes, makes,
    or moves a file (`_LAUNCH_PY_WRITE_ATTRIBUTES`, a one-argument `replace`, a `copy` with
    an argument)."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "open":
            if not _launch_python_read_open(node):
                return False
        elif isinstance(func, ast.Attribute):
            if (func.attr in _LAUNCH_PY_WRITE_ATTRIBUTES
                    or func.attr == "replace" and len(node.args) < 2
                    or func.attr == "copy" and (node.args or node.keywords)):
                return False
    return True


# What a line may write beside a python and still have its text read as data by the
# launch-start and remote-delete rules (#1861, second review of PR #1894): a document, a
# message, a log, or a patch. Python imports no file with one of these suffixes and runs
# none at startup, and no command of a text line or a line of inert programs runs a file.
# Every other name is code as far as the policy can tell: a module (`shlex.py`, a package's
# `__init__.py`, `.pyc`, `.so`), a startup file (`sitecustomize.py`, a `.pth` file), a
# script (`.sh`, `.sed`, `.awk`), and a file with no suffix.
_LAUNCH_DATA_SUFFIXES = frozenset({".md", ".txt", ".json", ".log", ".diff", ".patch"})
# Text that names where python finds its modules or what it runs at startup: a line that
# writes a file and holds any of it is no data line either.
_LAUNCH_IMPORT_PATH = re.compile(
    r"sys\s*\.\s*path|PYTHON(?:PATH|STARTUP|HOME|USERBASE)|(?<![\w.-])site(?![\w-])"
    r"|(?:site|user)customize|site-packages|__pycache__")
# The arguments of a path's own `open` method: a mode, a buffer size, an encoding.
_LAUNCH_PY_OPEN_MODE = re.compile(r"[\w+-]*")
# The one JSON file that is no document (#1892, review of PR #1894): the project config,
# whose `lint_command` and `test_command` the stop gate runs. The settings and hook files of
# a runtime are JSON too, and their own rule denies an agent's write to them.
_LAUNCH_GATE_CONFIG = re.compile(r"(?:^|/)\.agents/config\.json$", re.IGNORECASE)


def _launch_data_path(path):
    """Whether the literal path `path` names a file that no python imports and no command
    of a data line runs (`_LAUNCH_DATA_SUFFIXES`), as a line or a python program writes
    it. A path the shell expands, one that ends in a directory, one with no suffix or any
    other suffix, and one under a `__pycache__` directory are not."""
    if isinstance(path, bytes):
        path = path.decode("latin-1")
    if not isinstance(path, str) or _LAUNCH_UNREAD_WORD.search(path) or "__pycache__" in path:
        return False
    if _LAUNCH_GATE_CONFIG.search(os.path.normpath(path)):
        return False
    return os.path.splitext(os.path.basename(path))[1].lower() in _LAUNCH_DATA_SUFFIXES


def _launch_python_data_writes(code, text_replace=False):
    """Whether no python can import or run what the python program `code` writes (#1861,
    second review of PR #1894), for a program `_launch_inert_python` accepts: `python3 -c`
    and `python3 -` put the current directory first on `sys.path`, so a program that
    writes `shlex.py` there and imports `shlex` runs what it wrote.

    A program that writes no file (`_launch_python_read_only`) passes. One that writes:

    - names every path in a literal with a suffix of `_LAUNCH_DATA_SUFFIXES`
      (`_launch_data_path`): the first argument of each builtin `open` that is no read
      (`_launch_python_read_literals`), the joined arguments of each `Path` or `PurePath`
      that is not read where it is made, and the target of each one-argument `replace`
      or `copy`. An inert program takes a path from nowhere else;
    - takes no `parent` of a path but as the receiver of `mkdir`, and no `parents`: a
      file may be written at the directory part of a literal (`shlex.py/x.md`);
    - imports only before its first statement that is no import, so nothing is imported
      after a write. The suffixes, not this, keep out a module the standard library
      imports on its own later (`str.encode("idna")` imports `stringprep`).

    A program the policy cannot parse does not pass. A `replace` with two arguments is a
    replacement in a string and names no path; this test still refuses one whose
    arguments are not literals (`s.replace(old, new)`), which the remote-delete readers
    keep as it is. With `text_replace`, the launch-start rule's reading (#1892), such a
    call is passed over, as one with literal arguments is: the base allows a python
    heredoc that edits a document this way beside text naming the launcher
    (`VerdictTest.LAUNCH_DATA_WRITES`)."""
    if _launch_python_read_only(code):
        return True
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    body = list(tree.body)
    while body and isinstance(body[0], (ast.Import, ast.ImportFrom)):
        body.pop(0)
    if any(isinstance(node, (ast.Import, ast.ImportFrom))
           for statement in body for node in ast.walk(statement)):
        return False
    calls = {id(node.func): node for node in ast.walk(tree) if isinstance(node, ast.Call)}
    reads = _launch_python_read_literals(tree, calls)
    made = {id(node.value) for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr == "mkdir" and id(node) in calls}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and (
                node.attr == "parents" or node.attr == "parent" and id(node) not in made):
            return False
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name not in _LAUNCH_INERT_PATH_CALLS:
            continue
        arguments = list(node.args) + [keyword.value for keyword in node.keywords]
        if text_replace and name == "replace" and len(node.args) >= 2:
            continue
        if not all(isinstance(argument, ast.Constant) for argument in arguments):
            return False
        if (name == "replace" and len(node.args) >= 2 or name == "copy" and not arguments
                or len(arguments) == 1 and id(arguments[0]) in reads):
            continue
        values = [argument.value.decode("latin-1") if isinstance(argument.value, bytes)
                  else argument.value for argument in arguments]
        if name == "open" and isinstance(func, ast.Attribute):
            # A path's own `open`: the path is its receiver, judged where it is made.
            if not all(isinstance(value, int) or isinstance(value, str)
                       and _LAUNCH_PY_OPEN_MODE.fullmatch(value) for value in values):
                return False
            continue
        if name == "open":
            if id(node.args[0] if node.args else None) in reads:
                continue
            values = values[:1] if node.args else [
                keyword.value.value for keyword in node.keywords if keyword.arg == "file"]
            if not values:
                return False
        elif name in ("Path", "PurePath"):
            if not all(isinstance(value, str) for value in values):
                return False
            values = [os.path.join(*values) if values else ""]
        if not all(_launch_data_path(value) for value in values):
            return False
    return True


def _launch_text_line_writes_code(command, commands, text_replace=False):
    """Whether the text line `command` (`_launch_text_line`) may import or run a file it
    writes (#1861, second review of PR #1894; #1890), so that its text is no data to the
    remote-delete rule, nor to the launch-start rule (#1892, which passes `text_replace`
    on to `_launch_python_data_writes`). A text line holds no shell, no script file of a sed or an awk and
    no runner, so what may run a written file is a python (the inert program of a heredoc,
    which imports from the current directory, or a bystander script) or a `git commit`,
    which runs the hooks of the repository.

    Beside either, the line writes only literal paths with a suffix of
    `_LAUNCH_DATA_SUFFIXES` (`_launch_data_path`): each redirection target, each operand
    of `tee`, each file an in-place sed rewrites, and each path a python program of the
    line writes (`_launch_python_data_writes`); and a line that writes any file names no
    module search path or startup file (`_LAUNCH_IMPORT_PATH`). A line with neither a
    python nor a commit runs nothing it wrote."""
    if not any(c.words and (_LAUNCH_PYTHON.fullmatch(c.words[0])
                            or tuple(c.words[:2]) == ("git", "commit")) for c in commands):
        return False
    heredocs = {}
    segments = _split(command, False, heredocs, {})[0]
    programs = _launch_inert_programs(segments, heredocs)
    bodies = [heredocs[index][0] for index, segment in enumerate(segments)
              if segment in programs]
    targets = _launch_redirects(_launch_line_texts(command, commands, segments))[0]
    if any(unread for _, unread in targets):
        return True
    writes = [target for target, _ in targets]
    for c in commands:
        words = list(c.words)
        if words and words[0] == "tee":
            writes += [w for w in words[1:] if not w.startswith("-")]
        elif _launch_sed_in_place(words):
            writes += _launch_sed_files(words)
    if not (all(map(_launch_data_path, writes))
            and all(_launch_python_data_writes(body, text_replace) for body in bodies)):
        return True
    wrote = writes or not all(map(_launch_python_read_only, bodies))
    return bool(wrote and _LAUNCH_IMPORT_PATH.search(command))


def _launch_bystanders_safe(command, commands, segments, quiet, bodies):
    """Whether the bystanders of a text line (`_launch_bystander`) run nothing the line
    wrote (#1204). A python bystander runs a repository script: the line then writes no file
    that script could run or import (`_LAUNCH_BYSTANDER_WRITE`) and no path the shell expands,
    through a redirection, `tee`, or an in-place sed, holds only python programs that write
    nothing (`bodies`, `_launch_python_read_only`), and changes no directory first."""
    if not any(c.words and _LAUNCH_PYTHON.fullmatch(c.words[0]) and _launch_bystander(c.words)
               for c in commands):
        return True
    if any(_shell_words(s)[0] in _LAUNCH_NAVIGATION for s in quiet):
        return False
    targets = _launch_redirects(_launch_line_texts(command, commands, segments))[0]
    if any(unread for _, unread in targets):
        return False
    writes = [t for t, _ in targets]
    for c in commands:
        words = list(c.words)
        if words and words[0] == "tee":
            writes += [w for w in words[1:] if not w.startswith("-")]
        elif _launch_sed_in_place(words):
            writes += _launch_sed_files(words)
    if any(_LAUNCH_UNREAD_WORD.search(w) or _LAUNCH_BYSTANDER_WRITE.search(form)
           for w in writes for form in _launch_path_forms(w)):
        return False
    return all(_launch_python_read_only(body) for body in bodies)


def _launch_data_only(words, raw, programs):
    """Whether a command of a line only reads, prints, or writes data (#905, #1036): a text
    program (`_launch_text_only`), `mkdir` or `tee` (`_LAUNCH_DATA_WRITERS`), an inert sed
    (`_launch_inert_sed`, #1204) that edits in place or reads no file naming the launcher
    (printing the launcher stays a floor start, as before), or an inert python program
    (`raw` among `programs`, see _launch_inert_programs)."""
    return (_launch_text_only(words) or bool(words) and words[0] in _LAUNCH_DATA_WRITERS
            or _launch_inert_sed(words) and (_launch_sed_in_place(words) or not any(
                _launch_names(w) or _LAUNCH_NAME.search(w) for w in _launch_sed_files(words)))
            or raw is not None and raw in programs)


def _launch_read_text(command):
    """The text of `command` the shell reads, for the marks `_launch_text_line` refuses
    (#1425): the line with each single-quoted part, each `$'...'` part, and each body of a
    heredoc whose delimiter is quoted written as `''`, since bash expands nothing there; an
    unquoted heredoc body and double-quoted text stay whole.

    The scan follows bash's quoting only up to the first place it may read otherwise: a
    construct opener (`_CONSTRUCT_OPENERS`), a `$(` or a backtick, an unquoted `#` (a comment
    may hold a quote), a `<<` that opens no heredoc `_HEREDOC` reads, a heredoc body that does
    not end on its exact delimiter line, or a quote left open. At any of these it returns the
    whole line, so the marks are found as before #1425; only a line whose quoting it reads
    exactly as bash does has its quoted text set aside."""
    out, pending, quote, i, n = [], [], None, 0, len(command)
    while i < n:
        c = command[i]
        if quote == '"':
            if c == "\\" and i + 1 < n:
                out.append(command[i:i + 2])
                i += 2
                continue
            quote = None if c == '"' else quote
            out.append(c)
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            out.append(command[i:i + 2])
            i += 2
            continue
        if c == "$" and command[i + 1:i + 2] in _SPECIAL_PARAMETERS:
            out.append(command[i:i + 2])  # `$$'` is the PID, then a plain quote
            i += 2
            continue
        if c == "$" and command[i + 1:i + 2] == "'":
            end, closed = _ansi_c_end(command, i)
            if not closed:
                return command
            out.append("$''")
            i = end
            continue
        if c == "'":
            end = command.find("'", i + 1)
            if end == -1:
                return command
            out.append("''")
            i = end + 1
            continue
        if c == "#":
            return command
        if command.startswith("<<<", i):
            out.append("<<<")
            i += 3
            continue
        if command.startswith("<<", i):
            match = _HEREDOC.match(command, i)
            if match is None:
                return command
            pending.append((match.group(3), bool(match.group(1)), bool(match.group(2))))
            out.append(match.group(0))
            i = match.end()
            continue
        if c == "\n" and pending:
            out.append(c)
            bodies, i = _heredoc_bodies(command, i + 1, [(d, dash) for d, dash, _ in pending])
            for (body, fed), (_, _, quoted) in zip(bodies, pending):
                if fed is None:
                    return command
                out.append("''" if quoted else body)
                out.append("\n")
            pending = []
            continue
        quote = '"' if c == '"' else None
        out.append(c)
        i += 1
    read = "".join(out)
    if quote or pending or any(mark in read for mark in ("$(", "`")) or (
            _CONSTRUCT_OPENERS.search(read)):
        return command
    return read


def _launch_text_line(command, commands):
    """Whether every command of a line only reads or prints its words, or writes them as data
    (#905, #1036).

    Each segment of the line, as typed, starts with a bare text program (`_launch_text_only`),
    so no path, assignment, keyword, or wrapper stands before one, and no command keeps a
    prefix. A substitution whose output another program could run, a process substitution, or
    a parameter transformation (`${x@P}`) keeps the line out.

    A segment may also be a bare `mkdir` or `tee` (`_LAUNCH_DATA_WRITERS`), or a bare python
    reading its program from a heredoc when that program can start no role
    (`_launch_inert_programs`), so a heredoc or a `printf` written to a file, a `mkdir` before
    it, or a python edit of a document may name the launcher in its data (#1036). A line with
    such a segment and a construct the shared guard finds (`_unmodelled`, #1058) keeps out:
    bash may end its heredoc bodies elsewhere than _split.

    A substitution counts where the shell runs it, as _split finds it: unquoted, in double
    quotes, or in an unquoted heredoc body. In single quotes, or in the body of a heredoc whose
    delimiter is quoted (`<<'EOF'`, `<<"EOF"`), `$(` and backticks are text: bash expands no
    line of such a body (bash manual, Here Documents), so a verdict may name the launcher in
    Markdown code spans (#930). A heredoc whose delimiter _split cannot read is parsed as
    commands, and a heredoc fed to a shell is a substitution, so neither is exempt. A line with
    a construct whose operators _split does not model (`_CONSTRUCT_OPENERS`: `${...}`, `$[...]`,
    `((...))`, an extglob pattern), or one the shared guard finds (`_unmodelled`, #1058), keeps
    the check before #930: any `$(` or backtick in its text keeps it out.

    A process substitution, a parameter transformation, and those openers count only in the
    text the shell reads (`_launch_read_text`, #1425): a single-quoted argument or a quoted
    heredoc body of a text command is text, so a verdict may spell `<(`, `${x@P}`, or `**(`
    beside the launcher's name.

    A line that writes git or gh configuration (a redirection into `.gitconfig`, `.git/config`,
    `gh/config.yml`, or to a path the shell expands) keeps `git commit` and the gh text
    subcommands out: they run the editor, fsmonitor, or signing program it sets (#942).
    """
    read = _launch_read_text(command)
    if any(mark in read for mark in ("<(", ">(")) or _parameter_transformation(read):
        return False
    if any(mark in command for mark in ("$(", "`")) and (
            _CONSTRUCT_OPENERS.search(read) or _unmodelled(command) is not None):
        return False
    heredocs = {}
    segments, substitutions = _split(command, False, heredocs, {})
    if substitutions:
        return False
    programs = _launch_inert_programs(segments, heredocs)
    # As typed, so a quoted `'D=x'` is the program it names, not an assignment.
    quiet = [s for s in segments if _launch_quiet(s.split())]
    if not (all(s in quiet or _launch_data_only(_shell_words(s), s, programs)
                or _launch_bystander(_shell_words(s)) for s in segments)
            and all(not c.prefix and (_launch_quiet(c.words) or _launch_bystander(c.words)
                                      or _launch_data_only(c.words, None if c.requoted
                                                           else c.raw, programs))
                    for c in commands)):
        return False
    bodies = [heredocs[index][0] for index, s in enumerate(segments) if s in programs]
    if not _launch_bystanders_safe(command, commands, segments, quiet, bodies):
        return False
    if (not all(_launch_text_only(_shell_words(s)) for s in segments)
            and _unmodelled(command) is not None):
        return False
    if quiet and not _launch_quiet_line(command, commands, segments, quiet, programs):
        return False
    if any(c.words[0] in _LAUNCH_TEXT_SUBCOMMANDS for c in commands):
        targets = _launch_redirects(_launch_line_texts(command, commands, segments))[0]
        return not any(unread or _launch_config_file(t) for t, unread in targets)
    return True


def _launch_line_start(command):
    """The rule before #905, over the whole line: it names the launcher and the subcommand
    word, in one segment or across several (`cat <launcher> | <program> - start`); the
    hidden `supervise` counts as `start` (#942)."""
    return ((_LAUNCHER in command or bool(_LAUNCH_NAME.search(command)))
            and bool(_LAUNCH_SUBCOMMAND_WORD.search(command)))


# The pythons whose `-c` program `_launch_inert_line` reads as python: the interpreter under
# its own name. Another shell of the language (`ipython`, whose `run /a/b.py -x` is a valid
# expression that runs a file) reads the same text otherwise.
_LAUNCH_INERT_PYTHONS = re.compile(r"python(?:3(?:\.\d+)?)?")


def _launch_inert_line(command, python):
    """The commands of the line `command` as (command, words, index of its program word or
    None) triples when the line is a line of inert programs, else None (#1861, template ADR
    0070, Classes added with ticket 104.3): the text of its awk and python programs reaches
    no shell, and no command of it runs a file.

    The line holds no substitution and nothing but its commands, typed as its own segments
    and joined by `_LAUNCH_DATA_LINE_JOINS`. Each has no prefix, is run by no runner or
    wrapper, and is typed in literal words (`_launch_literal_words`: no expansion, glob,
    redirection, or quote but a whole single-quoted word), and is one of:

    - an inert awk (`_launch_inert_awk`), whose output only the terminal or text programs
      read (`_launch_typed_texts`);
    - a bare python (`_LAUNCH_INERT_PYTHONS`) whose first option is `-c` and whose program
      is one single-quoted word that `python`, the calling rule's test of a program's text,
      accepts, with that output;
    - a text program (`_launch_text_only`, never a git or gh subcommand), which may also be
      typed with whole double-quoted words the shell expands nothing in
      (`_launch_reader_words`).

    A python program that writes a file (`_launch_python_read_only`) is the only python of
    its line: `python3 -c` puts the current directory first on `sys.path`, so another one
    could import what it wrote. So could the program itself (second review of PR #1894):
    it writes only documents, by literal paths no python imports, and imports nothing
    after its first statement that is no import (`_launch_python_data_writes`), and its
    line names no module search path or startup file (`_LAUNCH_IMPORT_PATH`). No sed,
    script, shell, runner, or redirection stands on such a line; any other line is
    none."""
    segments, substitutions = _split(command, False, {}, {})
    if substitutions or not segments:
        return None
    start, gaps = 0, []
    for segment in segments:
        found = command.find(segment, start)
        if found < 0:
            return None
        gaps.append(command[start:found].strip(" \t\n"))
        start = found + len(segment)
    if (gaps[0] or command[start:].strip(" \t\n")
            or any(gap not in _LAUNCH_DATA_LINE_JOINS for gap in gaps[1:])):
        return None
    commands = _line_commands(command)
    if sorted(c.raw for c in commands) != sorted(segments):
        return None
    typed = _launch_typed_texts(command)
    line, programs = [], []
    for c in commands:
        words = list(c.words)
        literal = _launch_literal_words(c.raw)
        if (not words or c.prefix or c.requoted or c.hidden or c.runtime or c.unread
                or c.fed != _NOT_FED
                or words != ([text for text, _ in literal] if literal is not None
                             else _launch_reader_words(c.raw))):
            return None
        data = None
        if literal is not None and words[0] in _LAUNCH_AWKS:
            if not _launch_inert_interpreter(c, typed):
                return None
            # The program's place, as `_launch_inert_awk` finds it: after a leading `-F`.
            data = 1
            if words[1].startswith("-F"):
                data += 1 if len(words[1]) > 2 else 2
        elif literal is not None and _LAUNCH_PYTHON.fullmatch(words[0]):
            if not (_LAUNCH_INERT_PYTHONS.fullmatch(words[0])
                    and len(words) > 2 and words[1] == "-c" and literal[2][1]
                    and c.raw in typed and python(words[2])):
                return None
            data = 2
            programs.append(words[2])
        elif words[0] in _LAUNCH_TEXT_SUBCOMMANDS or not _launch_text_only(words):
            return None
        line.append((c, words, data))
    if len(programs) > 1 and not all(map(_launch_python_read_only, programs)):
        return None
    # Nor may the one that writes import or run what it wrote itself (second review of PR
    # #1894): it writes documents only, and its line names no module search path.
    if not all(map(_launch_python_data_writes, programs)) or (
            not all(map(_launch_python_read_only, programs))
            and _LAUNCH_IMPORT_PATH.search(command)):
        return None
    return line


# The functions of python's `re` module whose first argument is a regular expression.
_LAUNCH_RE_PATTERN_CALLS = frozenset({
    "findall", "search", "match", "fullmatch", "finditer", "sub", "subn", "split", "compile"})


def _launch_inert_patterns(code):
    """Whether the python program `code` is inert once each pattern it gives the `re`
    module is read as an empty string (#1861, template ADR 0070, Classes added with ticket
    104.3). `_launch_inert_python` refuses a string that is the launcher's name by itself,
    since a program could open it; a string literal that is the first argument of a call
    of `re.<function>` (`_LAUNCH_RE_PATTERN_CALLS`) goes to the regular-expression
    compiler and to no path call. The name `re` is the module: the program binds it only
    by `import re`, never by an alias, a `from` import, an assignment, a parameter, a
    loop or `with` target, a definition, or a `global` or `nonlocal` statement. Every other
    string, name, import, and path call is judged by `_launch_inert_python` as before, on
    the program written out again from its syntax tree."""
    if re.search(r"coding[:=]", "\n".join(code.split("\n")[:2])):
        return False
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    patterns = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            bound = [alias.asname or alias.name.split(".")[0] for alias in node.names
                     if alias.name != "re" or alias.asname]
        elif isinstance(node, ast.ImportFrom):
            bound = [alias.asname or alias.name for alias in node.names]
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound = node.names
        elif isinstance(node, ast.Name):
            bound = [] if isinstance(node.ctx, ast.Load) else [node.id]
        elif isinstance(node, ast.arg):
            bound = [node.arg]
        elif isinstance(node, ast.alias):
            bound = []  # judged with its import statement
        else:
            bound = [getattr(node, "name", None), getattr(node, "rest", None)]
        if "re" in bound:
            return False
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in _LAUNCH_RE_PATTERN_CALLS
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "re"
                and node.args and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, (str, bytes))):
            patterns.append(node.args[0])
    if not patterns:
        return False
    for pattern in patterns:
        pattern.value = ""
    try:
        return _launch_inert_python(ast.unparse(tree))
    except (ValueError, RecursionError, MemoryError):
        return False


def _launch_inert_code(code):
    """Whether the launch-start rule takes the text of the `python3 -c` program `code` for
    data on a line of inert programs (`_launch_inert_line`): the base's test, or that test
    with the patterns of the `re` module set aside (`_launch_inert_patterns`)."""
    return _launch_inert_python(code) or _launch_inert_patterns(code)


def _launch_named_in_data(command):
    """Whether the line `command`, which names the launcher, names it only in the text of
    inert programs no command of the line can run (#1861, template ADR 0070, Classes added
    with ticket 104.3): the line is a line of inert programs (`_launch_inert_line`), and no
    word outside its awk and python programs names the launcher, as the floor reads a name
    (`_launch_line_start`). A word outside them that names it keeps the whole line read."""
    line = _launch_inert_line(command, _launch_inert_code)
    if line is None:
        return False
    rest = "\n".join(" ".join(word for i, word in enumerate(words) if i != data)
                     for _, words, data in line)
    return not (_LAUNCHER in rest or _LAUNCH_NAME.search(rest))


def _launch_hook_readers(command):
    """The texts of the commands of the line `command` that only read the files they name,
    though they are no reader of `_launch_reader`, for the hook-write check (#1861 AC8;
    template ADR 0070, Classes added with ticket 104.3): a sed that only prints
    (`_launch_sed_prints`) and an inert awk (`_launch_inert_interpreter`), each a bare
    program typed in literal words (`_launch_literal_words`, so with no redirection) whose
    output only the terminal or text programs read (`_launch_typed_texts`).

    The line can run none of its own text: it holds no substitution, and every other
    command of it is a bare text program (`_launch_text_only`, never a git or gh
    subcommand). A line with a `cd`, a shell, a runner, a wrapper, a prefix, or any other
    program has none, so its sed and awk keep the check's deny; a redirection into a hooks
    path, and every other command of the line, is judged as before."""
    if not re.search(r"\b(?:sed|[gmn]?awk)\b", command) or (
            _split(command, False, {}, {})[1]):
        return frozenset()
    typed = _launch_typed_texts(command)
    readers = set()
    for c in _line_commands(command):
        words = list(c.words)
        if (not words or c.prefix or c.requoted or c.hidden or c.runtime or c.unread
                or c.fed != _NOT_FED):
            return frozenset()
        if (_launch_literal_words(c.raw) is not None and c.raw in typed
                and (_launch_sed_prints(c) or (
                    words[0] in _LAUNCH_AWKS and _launch_inert_interpreter(c, typed)))):
            readers.add(c.raw)
        elif words[0] in _LAUNCH_TEXT_SUBCOMMANDS or not _launch_text_only(words):
            return frozenset()
    return frozenset(readers)


def _launch_start_kind(command, commands, unread=None):
    """What makes a line a start of a role, or None: "start" when it may run `agent_launch.py
    start`, matched on its parsed words (#905), or copies the launcher, else the write it
    makes that may run as a program: "hook" for a git hook or configuration file, "python"
    for a python heredoc's unread write (`_launch_start_reason`, #1321). A dict given as
    `unread` gets under "code", for a "start" none of the line's commands was read as,
    what the rule could not read, which the reason names (#1861).

    A line of text commands only (`_launch_text_line`) may name the launcher in its text.
    Every other line keeps the rule before #905 as a floor, widened to the whole line, so the
    launcher named in code (`python3 -c`, `perl -e`), read through a redirection or a pipe,
    or spelled in an assignment, with the subcommand as its own word, stays a start; the
    word-by-word match then adds the shapes that floor missed (an abbreviated or unread
    subcommand). Only the text exemption removes a deny the old rule gave, and the one for a
    line of inert programs that names the launcher only in the text of an inert awk or
    `python3 -c` program (`_launch_named_in_data`, #1861).

    Any line, text or not, that writes a git hook or moves the hooks (`_launch_hook_writes`)
    or copies the launcher (`_launch_copies`) is a start, as is one that writes a hook through
    a path the shell expands (`_launch_expanded_hook_writes`) or writes a git configuration
    file with content the policy cannot read as plain (`_launch_config_writes`), or runs a
    python heredoc that writes to a computed path or hides the launcher's path
    (`_launch_python_unread_writes`, #1129); a line that is not text also is when an
    interpreter reads code naming the launcher (`_launch_code_reads`), and the floor and
    the word match take the module (`-m scripts.agent_launch`) as the launcher (#942).

    Each of those writes is denied whether or not the line names the launcher, so on a line
    that does not name it the write is reported as its own kind, and a line that names the
    launcher is a "start" (#1321).

    On a text line, what its commands print and the heredocs they read are data no command
    of the line runs, so only the redirections, the words of its writers (`mkdir`, `tee`,
    python), and the program a python reads may name a hook (#1036).

    A `coproc` is judged as the command it runs, and the code reads see the words with each
    substitution kept, so a program the shell builds on a line that names the launcher
    (`sh -c "$(sed ... <<< <launcher>) sta""rt"`) is code the policy cannot read (#1203).
    """
    commands = _launch_coprocs(commands)
    text_line = _launch_text_line(command, commands)
    # The line as typed and as its words read once quotes are gone (`'.git/'hooks`); every
    # line is lexed again for its redirections, since a glob or a variable can name a hook.
    # Only the searches below read it, so a line none can match need not join it (#1502).
    text = _launch_searched_text(command, commands)
    names = bool(_LAUNCH_NAME.search(text)) or any(
        _any_word(c.words, _launch_names_word) for c in commands)
    heredocs = {}
    segments, substitutions = _split(command, False, heredocs, {})
    targets, sources = _launch_redirects(
        _launch_line_texts(command, commands, segments, substitutions))
    named, writers = None, commands
    if text_line:
        writers = [c for c in commands if not _launch_text_only(c.words)]
        programs = [body for index, segment in enumerate(segments)
                    if not _launch_data_only(_shell_words(segment), None, ())
                    for body in heredocs.get(index) or () if body is not None]
        named = "\n".join(itertools.chain(
            (c.raw for c in writers), (_launch_text(c.words) for c in writers), programs))
    # A sed that only prints and an inert awk read the hooks path they name (#1861 AC8).
    hook_readers = _launch_hook_readers(command)
    # A write git may run is reported as what it writes only on a line that does not name
    # the launcher: one that names it keeps the launch-start reason (#1321).
    if (_launch_hook_writes(text, [c for c in commands if c.raw not in hook_readers],
                            targets, named)
            or _launch_expanded_hook_writes(
                [c for c in writers if c.raw not in hook_readers], targets,
                bool(substitutions))
            or _launch_config_writes(command, commands, targets)):
        return "start" if names else "hook"
    if names and _launch_copies(commands, text_line, targets, sources):
        return "start"
    def unread_start(what):
        if unread is not None:
            unread["code"] = what
        return "start"

    writes = set(map(_launch_python_unread_writes, _launch_python_heredocs(segments, heredocs)))
    if writes - {None}:
        return (unread_start(_LAUNCH_UNREAD_HEREDOC) if names or "start" in writes
                else "python")
    if text_line:
        # A text line may write a file that a python of the line imports or a commit
        # runs as a hook (#1892, second review of PR #1894): text that names the
        # launcher and its subcommand is data only while the line writes documents
        # alone beside either (`_launch_text_line_writes_code`, the reading the
        # remote-delete floor has).
        if _launch_line_start(command) and _launch_text_line_writes_code(
                command, commands, text_replace=True):
            return "start"
        return None
    # The text of an inert awk or `python3 -c` program is data on a line of inert programs
    # that names the launcher nowhere else (#1861).
    if names and _launch_named_in_data(command):
        return None
    if _launch_line_start(command) or any(_launch_start_words(c.words) for c in commands):
        return "start"
    if not names:
        return None
    if _launch_startup_file(command):
        return unread_start(_LAUNCH_UNREAD_STARTUP)
    # The marked words keep a substitution where it stands, so a program the shell builds
    # (`sh -c "$(...) start"`) is read as one (#1203).
    marked = _launch_coprocs(_line_commands(command, mark=True))
    reader = _launch_code_reader(command, list(commands) + marked,
                                 _launch_written_names(targets, commands))
    if reader is not None:
        return unread_start(reader)
    return None


def _launch_starts(command, commands):
    """Whether a line may start a role, or writes what git may run (`_launch_start_kind`)."""
    return _launch_start_kind(command, commands) is not None


def _launch_coprocs(commands):
    """The commands of a line with a leading `coproc` dropped (#1203): bash runs the rest
    as the command, so `coproc awk '...'` is judged as the awk it runs."""
    return [c if len(c.words) < 2 or c.words[0] != "coproc" else _Command(
        tuple(c.words)[1:], c.segment, c.workdir, c.prefix, c.raw, c.heredocs, c.hidden,
        c.runtime, c.unread, c.assignments, c.fed) for c in commands]


_ROLE_VARIABLE_REASON = ("The role markers {} set are fixed by scripts/agent_launch.py and "
                         "cannot be changed in the shell (template ADR 0063).")
_AGENT_PROTECTED_WRITE_REASON = ("Agents may not change {} in the shell (template ADR 0068).")
_MAIN_GROK_WRITE_REASON = ("Changing {} in the shell changes what a later Grok Build session "
                           "enforces and needs the maintainer's confirmation (template ADR "
                           "0068).")
_ROLE_NAME = "|".join(map(re.escape, ROLE_VARIABLES))
_ROLE_ASSIGNMENT = re.compile(
    rf"(?:^|[\s;&|(])(?:{_ROLE_NAME})(?:\[[^\]]*\])?(?:\+?=)")


def _role_variable_change(command):
    """The role variable a command tries to set or unset, or None."""
    match = _ROLE_ASSIGNMENT.search(command)
    if match:
        for name in ROLE_VARIABLES:
            if name in match.group(0):
                return name
    for name in ROLE_VARIABLES:
        if re.search(rf"\b(?:export|declare|typeset|readonly|local)\b[^;\n|&]*\b{name}\b",
                     command):
            return name
        if re.search(rf"\bunset\b[^;\n|&]*\b{name}\b", command):
            return name
        if re.search(rf"\benv\b[^;\n|&]*(?:\s-[^\s=]*)*\s-(?:u|U)\s+{name}\b", command):
            return name
    return None


def _realpath_safe(path):
    """`os.path.realpath(path)`, or `os.path.normpath(path)` when the OS rejects `path`."""
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return os.path.normpath(str(path))


def _enclosing_repo(real_path):
    """The checkout or worktree root containing `real_path` (first ancestor with `.git`),
    or None when `real_path` is not inside any git checkout on disk."""
    try:
        p = Path(real_path)
        for d in (p, *p.parents):
            git_entry = d / ".git"
            if git_entry.exists() or git_entry.is_symlink():
                return str(d)
    except (OSError, ValueError):
        return None
    return None


def _is_main_checkout_policy(dest, cwd=None):
    """True when `dest` targets `.agents/policy/` in the main checkout rather than the
    session's own worktree."""
    if not dest or not isinstance(dest, str):
        return False
    dest = re.sub(r"['\"`]", "", dest).strip()
    if not dest:
        return False
    dest_expanded = os.path.expanduser(dest)
    norm_dest = os.path.normpath(dest_expanded.replace("\\", "/"))
    session_cwd = (os.path.abspath(os.path.expanduser(str(cwd)))
                   if cwd is not None else os.getcwd())
    real_cwd = _realpath_safe(session_cwd)
    session_repo = _enclosing_repo(real_cwd)

    joined = (norm_dest if os.path.isabs(norm_dest)
              else os.path.normpath(os.path.join(session_cwd, norm_dest)))
    real_joined = _realpath_safe(joined)
    candidates = [real_joined] if real_joined == joined else [real_joined, joined]

    own_root = session_repo if session_repo is not None else real_cwd
    for cand in candidates:
        parts = [p for p in cand.replace("\\", "/").split("/") if p and p != "."]
        for i in range(len(parts) - 1):
            if not (_launch_glob_names(parts[i], ".agents")
                    and _launch_glob_names(parts[i + 1], "policy")):
                continue
            cand_repo = _realpath_safe("/" + "/".join(parts[:i]))
            if cand_repo == own_root:
                continue
            cand_git = os.path.join(cand_repo, ".git")
            if os.path.isfile(cand_git):
                continue
            if os.path.isdir(cand_git):
                return True
            if os.path.isdir(cand_repo):
                continue
            if cand_repo.startswith(own_root.rstrip("/") + "/"):
                continue
            return True
    return False


# The entries of a Grok directory that change what a later Grok Build session enforces
# (#1386): in a project's `.grok/`, the hook files, `config.toml` (its `[env]`,
# `[permission]`, `[mcp_servers]` and `[plugins]`), and the agent definitions, rules and
# roles (an agent's frontmatter may carry `hooks:`); in the user's `~/.grok` or `$GROK_HOME`,
# also the files that switch hooks off or repoint them (`disabled-hooks`, `hooks-paths`,
# folder trust, managed policy, requirements, sandbox profiles). The Grok user guide's
# hooks and sandbox chapters name them; `sessions/` and Grok's other state stay writable.
_GROK_PROTECTED_NAMES = frozenset({
    "hooks", "config.toml", "agents", "rules", "roles", "disabled-hooks", "hooks-paths",
    "trusted_folders.toml", "managed_config.toml", "requirements.toml", "sandbox.toml"})


def _grok_home_target(parts, same, tree=False):
    """The protected entry `parts` (an absolute path split into components) names under
    `$GROK_HOME` when it is set, else None: `same(part, name)` compares one component with
    an entry name. `~/.grok` itself is a `.grok` component, judged without this. With
    `tree`, a write of a whole tree onto `$GROK_HOME` itself counts too."""
    home = os.environ.get("GROK_HOME", "").strip()
    if not home:
        return None
    norm = os.path.normpath(os.path.expanduser(home))
    for root in dict.fromkeys((norm, _realpath_safe(norm))):
        root_parts = [p for p in root.replace("\\", "/").split("/") if p]
        if not root_parts or parts[:len(root_parts)] != root_parts:
            continue
        rest = parts[len(root_parts):]
        if not rest:
            if tree:
                return "$GROK_HOME"
            continue
        name = next((n for n in sorted(_GROK_PROTECTED_NAMES) if same(rest[0], n)), None)
        if name:
            return f"$GROK_HOME/{name}"
    return None


def _protected_destination_target(dest, cwd=None, tree=False):
    """The protected target name if `dest` targets settings, hooks, the records under
    `.agents/state/`, or the main checkout's policy code, else None. When `tree` is True, `dest` receives a whole directory tree."""
    if not dest or not isinstance(dest, str):
        return None
    dest = re.sub(r"['\"`]", "", dest).strip()
    if not dest:
        return None
    expanded = os.path.expanduser(dest)
    norm = os.path.normpath(expanded.replace("\\", "/"))
    parts = [p for p in norm.split("/") if p and p != "."]
    if not parts:
        return None

    candidate_parts_list = [parts]
    if cwd and not os.path.isabs(norm):
        cwd_expanded = os.path.abspath(os.path.expanduser(str(cwd)))
        joined = os.path.normpath(os.path.join(cwd_expanded, norm))
        joined_parts = [p for p in joined.replace("\\", "/").split("/") if p and p != "."]
        candidate_parts_list.append(joined_parts)

    for p_list in candidate_parts_list:
        if len(p_list) >= 2 and _launch_glob_names(p_list[-2], ".claude"):
            if _launch_glob_names(p_list[-1], "settings.json"):
                return ".claude/settings.json"
            if _launch_glob_names(p_list[-1], "settings.local.json"):
                return ".claude/settings.local.json"
        if (len(p_list) >= 2 and _launch_glob_names(p_list[-2], ".cursor")
                and _launch_glob_names(p_list[-1], "hooks.json")):
            return ".cursor/hooks.json"
        if (len(p_list) >= 2 and _launch_glob_names(p_list[-2], ".agents")
                and _launch_glob_names(p_list[-1], "hooks.json")):
            return ".agents/hooks.json"
        for i in range(len(p_list) - 1):
            if _launch_glob_names(p_list[i], ".grok"):
                grok = next((n for n in sorted(_GROK_PROTECTED_NAMES)
                             if _launch_glob_names(p_list[i + 1], n)), None)
                if grok:
                    return ".grok/hooks/" if grok == "hooks" else f".grok/{grok}"
            # The agent and launch records, in the main checkout or any worktree (#1131).
            if (_launch_glob_names(p_list[i], ".agents")
                    and _launch_glob_names(p_list[i + 1], "state")):
                return ".agents/state/"
        if tree and p_list:
            last = p_list[-1]
            if _launch_glob_names(last, ".claude"):
                return ".claude/settings.json"
            if _launch_glob_names(last, ".cursor"):
                return ".cursor/hooks.json"
            if _launch_glob_names(last, ".agents"):
                return ".agents/hooks.json"
            if _launch_glob_names(last, ".grok"):
                return ".grok/hooks/"
    # The user-level Grok files under a `$GROK_HOME` not named `.grok` (#1386).
    for p_list in [parts] if os.path.isabs(norm) else candidate_parts_list[1:]:
        grok_home = _grok_home_target(p_list, _launch_glob_names, tree)
        if grok_home:
            return grok_home

    if _is_main_checkout_policy(dest, cwd):
        return "the main checkout's .agents/policy/"
    return None


def _herestring_snippets(words):
    """Inline code fed via bash here-strings (`<<< 'code'` or `<<<'code'`)."""
    snippets = []
    k = 1
    while k < len(words):
        w = words[k]
        if w == "<<<" and k + 1 < len(words):
            snippets.append(words[k + 1])
            k += 2
            continue
        if w.startswith("<<<") and len(w) > 3:
            snippets.append(w[3:])
        k += 1
    return snippets


def _python_var_paths(code):
    """Literal path bindings in an inline Python snippet (`p = Path(...)`, `f = '...'`)."""
    bindings = {}
    for m in re.finditer(
            r"""\b([A-Za-z_]\w*)\s*=\s*(?:pathlib\.)?Path\s*\(\s*['"]([^'"]+)['"]\s*\)\s*/\s*['"]([^'"]+)['"]""",
            code):
        bindings[m.group(1)] = os.path.join(m.group(2), m.group(3))
    for m in re.finditer(
            r"""\b([A-Za-z_]\w*)\s*=\s*os\.path\.join\s*\(\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]+)['"]\s*\)""",
            code):
        bindings.setdefault(m.group(1), os.path.join(m.group(2), m.group(3)))
    for m in re.finditer(
            r"""\b([A-Za-z_]\w*)\s*=\s*(?:pathlib\.)?Path\s*\(\s*['"]([^'"]+)['"]\s*\)""",
            code):
        bindings.setdefault(m.group(1), m.group(2))
    for m in re.finditer(r"""\b([A-Za-z_]\w*)\s*=\s*['"]([^'"]+)['"]""", code):
        bindings.setdefault(m.group(1), m.group(2))
    return bindings


def _resolve_py_token(token, bindings):
    """Resolve a quoted literal or bound Python variable name to a path string, or None."""
    token = token.strip()
    if len(token) >= 2 and token[0] in ("'", '"') and token[-1] == token[0]:
        return token[1:-1]
    m_path = re.fullmatch(r"""(?:pathlib\.)?Path\s*\(\s*['"]([^'"]+)['"]\s*\)""", token)
    if m_path:
        return m_path.group(1)
    if token in bindings:
        return bindings[token]
    return None


def _write_interpreter(name):
    """Whether `_interpreter_write_destinations` reads the code of a program named `name`:
    python, perl, node, or ruby, its branches below; any other program writes nothing there
    (#1502)."""
    return bool(_LAUNCH_PYTHON.fullmatch(name) or name.startswith("perl")
                or name in ("node", "nodejs", "ruby"))


def _interpreter_write_destinations(c):
    """(path, is_tree) pairs written by interpreter one-liners, heredocs, or here-strings.
    Only the words of an interpreter below (`_write_interpreter`) are read, so a chain of
    runners, each of whose commands holds the rest of the chain, costs no more than its
    length (#1502)."""
    if not c.words:
        return []
    name = os.path.basename(c.words[0])
    if not _write_interpreter(name):
        return []
    words = list(c.words)
    destinations = []

    # 1. Python
    if _LAUNCH_PYTHON.fullmatch(name):
        code_snippets = _herestring_snippets(words)
        k = 1
        while k < len(words):
            word = words[k]
            if word == "-c" and k + 1 < len(words):
                code_snippets.append(words[k + 1])
                k += 2
                continue
            if word.startswith("-") and not word.startswith("--"):
                if word != "-" and re.match(r"^-[a-zA-Z]*c$", word) and k + 1 < len(words):
                    code_snippets.append(words[k + 1])
                    k += 2
                    continue
                if word.startswith("-c") and len(word) > 2:
                    code_snippets.append(word[2:])
            k += 1
        if c.heredocs:
            code_snippets.extend(h for h in c.heredocs if isinstance(h, str))

        for code in code_snippets:
            bindings = _python_var_paths(code)
            for m in re.finditer(
                    r"""(?:(?:io|codecs)\.)?open\s*\(\s*(?:file\s*=\s*)?([^,)\n]+?)(?:\s*,\s*(?:mode\s*=\s*)?['"]([rwabxt+]+)['"])?\s*[,)]""",
                    code):
                path = _resolve_py_token(m.group(1), bindings)
                mode = m.group(2)
                if not path:
                    continue
                if mode is None:
                    raw_arg = re.escape(m.group(1).strip())
                    if re.search(rf"""open\s*\(\s*(?:file\s*=\s*)?{raw_arg}\s*\)\s*\.(?:write|writelines)\b""", code):
                        destinations.append((path, False))
                    elif re.search(rf"""(?:dump|copyfileobj)\s*\([^;,\n]*,\s*open\s*\(\s*(?:file\s*=\s*)?{raw_arg}""", code):
                        destinations.append((path, False))
                elif any(ch in mode for ch in "wax+"):
                    destinations.append((path, False))

            for m in re.finditer(
                    r"""(?:pathlib\.)?Path\s*\(\s*['"]([^'"]+)['"]\s*\)\s*/\s*['"]([^'"]+)['"]\s*\)?\s*\.(?:write_text|write_bytes|write)\b""",
                    code):
                destinations.append((os.path.join(m.group(1), m.group(2)), False))

            for m in re.finditer(
                    r"""(?:pathlib\.)?Path\s*\(\s*([^,)\n]+?)\s*\)\s*\.(?:write_text|write_bytes|write)\b""",
                    code):
                path = _resolve_py_token(m.group(1), bindings)
                if path:
                    destinations.append((path, False))

            for m in re.finditer(
                    r"""(?:pathlib\.)?Path\s*\(\s*([^,)\n]+?)\s*\)\s*\.open\s*\(\s*(?:mode\s*=\s*)?['"]([rwabxt+]+)['"]""",
                    code):
                path = _resolve_py_token(m.group(1), bindings)
                mode = m.group(2)
                if path and mode and any(ch in mode for ch in "wax+"):
                    destinations.append((path, False))

            for var, bound_path in bindings.items():
                esc = re.escape(var)
                if re.search(rf"""\b{esc}\s*\.\s*(?:write_text|write_bytes|write|unlink)\b""", code):
                    destinations.append((bound_path, False))
                m_open = re.search(
                    rf"""\b{esc}\s*\.\s*open\s*\(\s*(?:mode\s*=\s*)?['"]([rwabxt+]+)['"]""", code)
                if m_open and any(ch in m_open.group(1) for ch in "wax+"):
                    destinations.append((bound_path, False))

            for m in re.finditer(
                    r"""shutil\.(copy|copy2|copyfile|copytree|move)\s*\(\s*([^,)\n]+?)\s*,\s*([^,)\n]+?)\s*[,)]""",
                    code):
                fn, src_tok, dst_tok = m.group(1), m.group(2), m.group(3)
                src = _resolve_py_token(src_tok, bindings)
                dest = _resolve_py_token(dst_tok, bindings)
                if dest:
                    destinations.append((dest, fn in ("copytree", "move")))
                    if src:
                        dest_base = os.path.basename(src.rstrip("/"))
                        destinations.append((os.path.join(dest, dest_base), False))

            for m in re.finditer(
                    r"""os\.(?:replace|rename)\s*\(\s*([^,)\n]+?)\s*,\s*([^,)\n]+?)\s*[,)]""",
                    code):
                src = _resolve_py_token(m.group(1), bindings)
                dest = _resolve_py_token(m.group(2), bindings)
                if dest:
                    destinations.append((dest, True))
                    if src:
                        dest_base = os.path.basename(src.rstrip("/"))
                        destinations.append((os.path.join(dest, dest_base), False))

            for m in re.finditer(
                    r"""os\.(?:remove|unlink)\s*\(\s*([^,)\n]+?)\s*[,)]""",
                    code):
                path = _resolve_py_token(m.group(1), bindings)
                if path:
                    destinations.append((path, False))

    # 2. Perl
    elif name in ("perl", "perl5") or name.startswith("perl"):
        has_inplace = False
        code_snippets = _herestring_snippets(words)
        operands = []
        k = 1
        while k < len(words):
            word = words[k]
            if word in ("-e", "-E") and k + 1 < len(words):
                code_snippets.append(words[k + 1])
                k += 2
                continue
            if word.startswith("-") and not word.startswith("--"):
                if re.match(r"^-[a-zA-Z]*i", word):
                    has_inplace = True
                if re.match(r"^-[a-zA-Z]*[eE]$", word) and k + 1 < len(words):
                    code_snippets.append(words[k + 1])
                    k += 2
                    continue
                if (word.startswith("-e") or word.startswith("-E")) and len(word) > 2:
                    code_snippets.append(word[2:])
            elif word != "<<<" and not word.startswith("<<<") and not word.startswith("-"):
                operands.append(word)
            k += 1
        if c.heredocs:
            code_snippets.extend(h for h in c.heredocs if isinstance(h, str))
        if has_inplace:
            destinations.extend((op, False) for op in operands)
        for code in code_snippets:
            for m in re.finditer(
                    r"""open\s*\(?\s*(?:my\s+)?(?:\$\w+|\w+)\s*,\s*['"]\s*([>+]+)\s*['"]?\s*,\s*['"]([^'"]+)['"]""",
                    code):
                if any(ch in m.group(1) for ch in ">+"):
                    destinations.append((m.group(2), False))
            for m in re.finditer(
                    r"""open\s*\(?\s*(?:my\s+)?(?:\$\w+|\w+)\s*,\s*['"]\s*([>+]+)\s*([^'"]+)['"]""",
                    code):
                if any(ch in m.group(1) for ch in ">+"):
                    destinations.append((m.group(2).strip(), False))
            for m in re.finditer(
                    r"""\brename\s*\(?\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]+)['"]""",
                    code):
                destinations.append((m.group(2), True))

    # 3. Node
    elif name in ("node", "nodejs"):
        code_snippets = _herestring_snippets(words)
        k = 1
        while k < len(words):
            word = words[k]
            if word in ("-e", "--eval", "-p", "--print") and k + 1 < len(words):
                code_snippets.append(words[k + 1])
                k += 2
                continue
            if (word.startswith("-e") or word.startswith("-p")) and len(word) > 2:
                code_snippets.append(word[2:])
            k += 1
        if c.heredocs:
            code_snippets.extend(h for h in c.heredocs if isinstance(h, str))
        for code in code_snippets:
            for m in re.finditer(
                    r"""\b(?:writeFileSync|writeFile|appendFileSync|appendFile|createWriteStream)\s*\(\s*['"]([^'"]+)['"]""",
                    code):
                destinations.append((m.group(1), False))
            for m in re.finditer(
                    r"""\b(copyFileSync|copyFile|cpSync|cp|renameSync|rename)\s*\(\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]+)['"]""",
                    code):
                fn, src, dest = m.group(1), m.group(2), m.group(3)
                destinations.append((dest, fn in ("cpSync", "cp", "renameSync", "rename")))
                dest_base = os.path.basename(src.rstrip("/"))
                destinations.append((os.path.join(dest, dest_base), False))

    # 4. Ruby
    elif name == "ruby":
        has_inplace = False
        code_snippets = _herestring_snippets(words)
        operands = []
        k = 1
        while k < len(words):
            word = words[k]
            if word == "-e" and k + 1 < len(words):
                code_snippets.append(words[k + 1])
                k += 2
                continue
            if word.startswith("-") and not word.startswith("--"):
                if re.match(r"^-[a-zA-Z]*i", word):
                    has_inplace = True
                if re.match(r"^-[a-zA-Z]*e$", word) and k + 1 < len(words):
                    code_snippets.append(words[k + 1])
                    k += 2
                    continue
                if word.startswith("-e") and len(word) > 2:
                    code_snippets.append(word[2:])
            elif word != "<<<" and not word.startswith("<<<") and not word.startswith("-"):
                operands.append(word)
            k += 1
        if c.heredocs:
            code_snippets.extend(h for h in c.heredocs if isinstance(h, str))
        if has_inplace:
            destinations.extend((op, False) for op in operands)
        for code in code_snippets:
            for m in re.finditer(
                    r"""(?:File|IO)\.(?:write|binwrite)\s*\(\s*['"]([^'"]+)['"]""",
                    code):
                destinations.append((m.group(1), False))
            for m in re.finditer(
                    r"""File\.open\s*\(\s*['"]([^'"]+)['"]\s*,\s*['"]([rwab+]+)['"]""",
                    code):
                if any(ch in m.group(2) for ch in "wa+"):
                    destinations.append((m.group(1), False))
            for m in re.finditer(
                    r"""(?:File\.rename|FileUtils\.(?:mv|cp|cp_r))\s*\(\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]+)['"]""",
                    code):
                src, dest = m.group(1), m.group(2)
                destinations.append((dest, True))
                dest_base = os.path.basename(src.rstrip("/"))
                destinations.append((os.path.join(dest, dest_base), False))

    return destinations


_DESTINATION_INTERPRETERS = frozenset({"perl", "perl5", "node", "nodejs", "ruby"})
_DESTINATION_WRITER_NAMES = (
    _LAUNCH_DESTINATION_PROGRAMS | _LAUNCH_COPY_PROGRAMS | _DESTINATION_INTERPRETERS | {"git"}
)


def _sed_scripts_and_files(words):
    """(has_inplace, scripts, input_files) for a `sed` invocation `words`."""
    operands = _launch_operands(list(words))
    has_inplace = False
    has_explicit_script = False
    scripts = []
    plain = []
    k = 0
    while k < len(operands):
        w = operands[k]
        if w == "--":
            plain.extend(operands[k + 1:])
            break
        if w in ("-e", "--expression") and k + 1 < len(operands):
            has_explicit_script = True
            scripts.append(operands[k + 1])
            k += 2
            continue
        if w in ("-f", "--file") and k + 1 < len(operands):
            has_explicit_script = True
            k += 2
            continue
        if w.startswith("--expression="):
            has_explicit_script = True
            scripts.append(w.split("=", 1)[1])
            k += 1
            continue
        if w.startswith("--file="):
            has_explicit_script = True
            k += 1
            continue
        if w.startswith("--in-place"):
            has_inplace = True
            k += 1
            continue
        if w.startswith("-") and w != "-":
            flags = w[1:]
            if "i" in flags:
                has_inplace = True
            e_pos = flags.find("e")
            f_pos = flags.find("f")
            i_pos = flags.find("i")
            if e_pos >= 0 and (i_pos < 0 or e_pos < i_pos):
                has_explicit_script = True
                if e_pos + 1 < len(flags):
                    scripts.append(flags[e_pos + 1:])
                elif k + 1 < len(operands):
                    scripts.append(operands[k + 1])
                    k += 2
                    continue
            elif f_pos >= 0 and (i_pos < 0 or f_pos < i_pos):
                has_explicit_script = True
                if f_pos + 1 == len(flags) and k + 1 < len(operands):
                    k += 2
                    continue
            k += 1
            continue
        plain.append(w)
        k += 1
    if has_explicit_script:
        return has_inplace, scripts, plain
    return has_inplace, plain[:1], plain[1:]


def _git_mv_rest(words):
    """Operands after `git [global-opts] mv`, or None when `words` is not `git mv`."""
    if not words or os.path.basename(words[0]) != "git":
        return None
    op = _LaunchOperands(words)
    k = 0
    while op.has(k) and op[k].startswith("-"):
        k += 2 if op[k] in _GIT_GLOBAL_VALUE_OPTIONS else 1
    if op.has(k) and op[k] == "mv":
        return op.all()[k + 1:]
    return None


def _may_be_destination_writer(c):
    """True when simple command `c` can write files from operands or interpreter input."""
    if not c.words:
        return False
    name = os.path.basename(c.words[0])
    if not name or any(ch in c.words[0] for ch in "$`*?[{"):
        return True
    if name in _DESTINATION_WRITER_NAMES or name.startswith("perl"):
        return True
    return bool(_LAUNCH_PYTHON.fullmatch(name))


def _grok_target(target):
    """Whether a protected destination target names the Grok Build configuration."""
    return target.startswith((".grok/", "$GROK_HOME"))


def _grok_write_possible(command, cwd=None):
    """Whether some spelling on `command` may resolve to a Grok file, so the main session's
    destination check is worth a second lexing: with the quotes and backslashes the shell
    removes taken out, the text names grok in any case, or holds an expansion or a glob the
    destination check resolves; or, with `$GROK_HOME` set, the text names its last component
    or a protected entry, or the session runs inside it. A session whose cwd (or its
    realpath) has a `.grok` component, in any case, is always checked, since a relative
    destination joined with that cwd may land in a Grok directory. Any other line spells
    every path it writes literally, and no literal path without these reaches a Grok file.
    A backslash-newline is dropped first, as the lexer drops it inside a word."""
    text = re.sub(r"[\"'\\]", "", command.replace("\\\n", "")).lower()
    if "grok" in text or any(ch in text for ch in "$`*?[{"):
        return True
    here = os.path.abspath(os.path.expanduser(str(cwd))) if cwd is not None else os.getcwd()
    for path in (here, _realpath_safe(here)):
        if path and ".grok" in path.lower().split(os.sep):
            return True
    home = os.environ.get("GROK_HOME", "").strip()
    if not home:
        return False
    norm = os.path.normpath(os.path.expanduser(home))
    if os.path.basename(norm).lower() in text or any(
            name in text for name in _GROK_PROTECTED_NAMES):
        return True
    return any(here == root or here.startswith(root.rstrip("/") + "/")
               for root in (norm, _realpath_safe(norm)))


def _grok_home_spelling(dest, values):
    """`dest` with `$GROK_HOME` (or `${GROK_HOME}`) replaced by its value in the hook's
    environment, which is the session's, when it is set and the line does not assign it;
    else `dest` unchanged. Other variables the line does not assign stay unread."""
    home = os.environ.get("GROK_HOME", "").strip()
    if not home or "GROK_HOME" in values or "GROK_HOME" not in dest:
        return dest
    return re.sub(r"\$(?:\{GROK_HOME\}|GROK_HOME(?!\w))", lambda _: home, dest)


def _agent_destination_shell_write(command, commands, cwd=None, accept=None):
    """The protected destination target if an agent command writes to settings, hooks,
    or the main checkout's policy, else None. With `accept`, only a target it accepts
    counts, so every destination on the line is checked until one does."""
    if ">" not in command and not any(_may_be_destination_writer(c) for c in commands):
        return None

    segments, substitutions = _split(command, False, {}, {})
    line = _LaunchLine(command, commands, segments, substitutions)

    session_cwd = (os.path.abspath(os.path.expanduser(str(cwd)))
                   if cwd is not None else os.getcwd())
    cur_dir = session_cwd
    dir_stack = []
    checked_redirects = set()

    def check_dest(dest, effective_cwd, tree=False):
        if not dest:
            return None
        spellings, _ = line.expand(_grok_home_spelling(dest, line.values))
        for spelling in spellings:
            if not spelling:
                continue
            exp = os.path.expanduser(spelling)
            full = (exp if os.path.isabs(exp)
                    else os.path.normpath(os.path.join(effective_cwd, exp)))
            target = _protected_destination_target(full, session_cwd, tree=tree)
            if target and (accept is None or accept(target)):
                return target
        return None

    for c in commands:
        if not c.words:
            continue

        prefix_cwd = cur_dir
        if c.prefix:
            for ch in _launch_chdirs(c.prefix):
                ch_exp = os.path.expanduser(line.expand(ch)[0][0])
                prefix_cwd = (os.path.normpath(ch_exp) if os.path.isabs(ch_exp)
                              else os.path.normpath(os.path.join(prefix_cwd, ch_exp)))

        git_cwd = prefix_cwd
        if c.workdir:
            wd_exp = os.path.expanduser(line.expand(c.workdir)[0][0])
            git_cwd = (os.path.normpath(wd_exp) if os.path.isabs(wd_exp)
                       else os.path.normpath(os.path.join(prefix_cwd, wd_exp)))

        name = os.path.basename(c.words[0])

        if name in ("cd", "pushd"):
            operands = _launch_operands(list(c.words))
            if operands:
                if name == "pushd":
                    dir_stack.append(cur_dir)
                nd_exp = os.path.expanduser(line.expand(operands[-1])[0][0])
                cur_dir = (os.path.normpath(nd_exp) if os.path.isabs(nd_exp)
                           else os.path.normpath(os.path.join(cur_dir, nd_exp)))
        elif name == "popd" and dir_stack:
            cur_dir = dir_stack.pop()

        # (dest, effective_cwd, is_tree)
        dests = []

        # 1. sed in-place and `w` script commands
        if name == "sed":
            has_inplace, scripts, input_files = _sed_scripts_and_files(c.words)
            if has_inplace:
                dests.extend((f, prefix_cwd, False) for f in input_files)
            for script in scripts:
                for m in re.finditer(r"(?<![\w\\])[wW]\s*([^\s;}]+)", script):
                    dests.append((m.group(1), prefix_cwd, False))
        else:
            op_cwd = git_cwd if name == "git" else prefix_cwd
            git_dests, _ = _launch_git_dir_destinations(c.words)
            is_archive_tree = name in ("tar", "bsdtar", "gtar", "unzip", "cpio", "pax",
                                       "7z", "7za", "7zr")
            for d in git_dests:
                dests.append((d, op_cwd, is_archive_tree))
            for d in _launch_write_destinations(c.words):
                dests.append((d, op_cwd, False))

        # 2. Target writers: resolving source basenames and directory-tree writes
        mv_rest = _git_mv_rest(c.words)
        if name in _LAUNCH_TARGET_WRITERS or mv_rest is not None:
            operands = mv_rest if mv_rest is not None else _launch_operands(list(c.words))
            op_cwd = git_cwd if mv_rest is not None else prefix_cwd
            dirs, files = _launch_option_values(operands, ("-t",), ("--target-directory",))
            if dirs:
                target_dirs, sources = dirs, files
            else:
                target_dirs, sources = files[-1:], files[:-1]
            cp_recursive = name == "cp" and any(
                w in ("--recursive", "--archive")
                or (w.startswith("-") and not w.startswith("--")
                    and any(f in w[1:] for f in "rRa"))
                for w in c.words[1:]
            )
            tree_writer = (
                cp_recursive
                or name in ("rsync", "ditto", "ln", "link", "mount", "bindfs")
            )
            for tgt in target_dirs:
                tgt_is_tree = tree_writer or (
                    (name == "mv" or mv_rest is not None) and not tgt.endswith("/")
                )
                dests.append((tgt, op_cwd, tgt_is_tree))
                for src in sources:
                    base = os.path.basename(src.rstrip("/"))
                    if base:
                        dests.append((os.path.join(tgt, base), op_cwd, False))

        # 3. Interpreter writes
        for d, is_tree in _interpreter_write_destinations(c):
            dests.append((d, prefix_cwd, is_tree))

        # 4. Redirections on this command
        if not c.requoted:
            cmd_targets, _ = _launch_redirects([c.raw])
            for target, _ in cmd_targets:
                checked_redirects.add(target)
                dests.append((target, prefix_cwd, False))

        for dest, eff_cwd, is_tree in dests:
            hit = check_dest(dest, eff_cwd, tree=is_tree)
            if hit:
                return hit

    # 5. Compound / substitution redirections not already attached to a simple command
    if ">" in command:
        line_texts = _launch_line_texts(command, commands, segments, substitutions)
        all_targets, _ = _launch_redirects(line_texts)
        for dest, _ in all_targets:
            if dest in checked_redirects:
                continue
            hit = check_dest(dest, cur_dir, tree=False)
            if hit:
                return hit

    return None


# The git subcommands that change a checkout's files, its index, or its HEAD (#1134).
_CHECKOUT_GIT_MUTATIONS = frozenset({
    "switch", "checkout", "reset", "restore", "commit", "merge", "rebase", "pull",
    "cherry-pick", "revert", "am", "apply", "stash", "clean", "rm", "mv", "add",
    "read-tree", "checkout-index", "update-index", "bisect", "sparse-checkout"})
# The `git stash`, `git bisect`, and `git sparse-checkout` actions and the `git apply`
# options that change nothing (git-bisect(1), git-sparse-checkout(1)).
_CHECKOUT_STASH_READS = frozenset({"list", "show", "create"})
_CHECKOUT_BISECT_READS = frozenset({"log", "visualize", "view", "terms", "help"})
_CHECKOUT_SPARSE_READS = frozenset({"list", "check-rules"})
_CHECKOUT_APPLY_READS = frozenset({"--check", "--stat", "--numstat", "--summary"})
_MAIN_CHECKOUT_MUTATION_REASON = (
    "The {} agent may not run {} in the main checkout ({}): it holds the live policy and hooks "
    "of every session, so a subagent changes only its own worktree; run the command there, or "
    "report what the main checkout needs to the Lead (#1134).")


def _main_checkout_root(directory):
    """The root of the main checkout that holds `directory` (its `.git` is a directory), or
    None when `directory` is in a linked worktree (its `.git` is a file) or in no checkout."""
    repo = _enclosing_repo(_realpath_safe(directory))
    if repo is not None and os.path.isdir(os.path.join(repo, ".git")):
        return repo
    return None


def _checkout_mutation(words):
    """The `git <subcommand>` or `gh pr checkout` that `words` runs when it changes the
    checkout it runs in, or None."""
    name = os.path.basename(words[0])
    if name == "gh":
        return "gh pr checkout" if _gh_command(list(words[1:]))[0] == ["pr", "checkout"] else None
    if name != "git":
        return None
    stripped = _strip_globals(_git_words(words))[0]
    sub = stripped[1] if len(stripped) > 1 else ""
    if sub not in _CHECKOUT_GIT_MUTATIONS:
        return None
    rest = stripped[2:]
    if sub == "stash" and rest and rest[0] in _CHECKOUT_STASH_READS:
        return None
    if sub == "bisect" and (not rest or rest[0] in _CHECKOUT_BISECT_READS):
        return None
    if sub == "sparse-checkout" and (not rest or rest[0] in _CHECKOUT_SPARSE_READS):
        return None
    if sub == "apply" and "--apply" not in rest and any(w in _CHECKOUT_APPLY_READS
                                                         for w in rest):
        return None
    return f"git {sub}"


def _git_global_paths(words):
    """The `--git-dir` and `--work-tree` values among the global options of git `words`."""
    git_dir = work_tree = None
    k = 1
    while k < len(words) and words[k].startswith("-") and words[k] != "-":
        word = words[k]
        for option in ("--git-dir", "--work-tree"):
            if word == option and k + 1 < len(words):
                value = words[k + 1]
            elif word.startswith(option + "="):
                value = word.split("=", 1)[1]
            else:
                continue
            if option == "--git-dir":
                git_dir = value
            else:
                work_tree = value
        k += 2 if word in _GIT_GLOBAL_VALUE_OPTIONS else 1
    return git_dir, work_tree


def _checkout_mutation_root(c, dirs, line, join):
    """The root of the main checkout that the checkout-changing command `c` (a git
    subcommand or `gh pr checkout`) changes when run in any of the directories `dirs`, or
    None (#1134). git and gh share it, since gh runs git with the environment it inherits:
    the work tree is the command's `--work-tree`, else its prefix's GIT_WORK_TREE, else each
    value the line exports or assigns; the git directory likewise from `--git-dir` and
    GIT_DIR. Unless both are set, git takes the missing one from its directory (`git -C`,
    else `dirs`: the work tree with GIT_DIR alone, the repository's index and HEAD with
    GIT_WORK_TREE alone), so that directory is judged too. `join` gives every path a word
    may spell."""
    words = list(c.words)
    git_dir = work_tree = None
    if os.path.basename(words[0]) == "git":
        git_dir, work_tree = _git_global_paths(words)
        if c.workdir:
            dirs = [p for d in dirs for p in join(d, c.workdir)]
    for word in c.prefix:
        if word.startswith("GIT_DIR="):
            git_dir = git_dir or word.split("=", 1)[1]
        elif word.startswith("GIT_WORK_TREE="):
            work_tree = work_tree or word.split("=", 1)[1]
    # Without its own, the command takes any value the line exports or assigns
    # (`export GIT_DIR=...;`, `GIT_DIR=...; export GIT_DIR`), each judged.
    git_dirs = [git_dir] if git_dir else line.values.get("GIT_DIR", [])
    work_trees = [work_tree] if work_tree else line.values.get("GIT_WORK_TREE", [])
    for tree in work_trees:
        for path in (p for d in dirs for p in join(d, tree)):
            root = _main_checkout_root(path)
            if root is not None:
                return root
    for value in git_dirs:
        for path in (p for d in dirs for p in join(d, value)):
            real_dir = _realpath_safe(path)
            if os.path.basename(real_dir) == ".git" and os.path.isdir(real_dir):
                return os.path.dirname(real_dir)
    if git_dirs and work_trees:
        return None
    for directory in dirs:
        root = _main_checkout_root(directory)
        if root is not None:
            return root
    return None


def _agent_main_checkout_mutation(command, commands, cwd):
    """(what, root) when a command on the line changes the main checkout: a git subcommand
    or `gh pr checkout` run where the session's cwd, a `cd` earlier on the line, a prefix's
    chdir, `git -C`, `--work-tree`, or `--git-dir` (or GIT_WORK_TREE, GIT_DIR) leads it into a
    checkout whose `.git` is a directory; else None (#1134). A linked worktree's `.git` is a
    file, so a command aimed at one keeps its decision. A word that expands to several
    spellings (a variable the line assigns more than once) is judged at each of them, so the
    command may run in any of a set of directories, and the line is denied when any of them
    reaches a main checkout."""
    return next(_main_checkout_commands(command, commands, cwd, _checkout_mutation), None)


# The sprint and sprint ticket branch names of scripts/lib/branches.py (SPRINT_BRANCH and
# TICKET_BRANCH; a test compares them), for the Lead's sprint-branch switch (#1136).
_SPRINT_BRANCH = re.compile(r"^feat/sprint-\d+[a-z]?-")
_SPRINT_TICKET_BRANCH = re.compile(r"^[a-z]+/ticket-\d+[a-z]?\.\d+[a-z]?-")
# A `git checkout` operand that names a commit rather than a branch, so it detaches HEAD: an
# object name, a revision with a suffix, or a remote-tracking or tag ref.
_DETACHING_OPERAND = re.compile(r"^(?:[0-9a-f]{7,64}|.*[~^].*|.*@\{.*|refs/(?!heads/).*"
                                r"|origin/.+|tags/.+)$")
_LEAD_SPRINT_SWITCH_REASON = (
    "{} takes the main checkout ({}) off its sprint branch {}, which the next dispatch starts "
    "from, so it needs the maintainer's confirmation. The Lead stays on the sprint branch and "
    "syncs it with python3 scripts/sprint_sync.py --issue <sprint issue>; a review or rebase "
    "runs in a worktree of its own (agent-delivery Section 7, #1136).")


def _sprint_branch_switch(words):
    """The `git switch`, `git checkout`, or `gh pr checkout` that `words` runs when it detaches
    the checkout's HEAD or moves it to a sprint ticket branch, or None (#1136). A command that
    creates a branch, restores paths, or names another branch is None."""
    name = os.path.basename(words[0])
    if name == "gh":
        return "gh pr checkout" if _gh_command(list(words[1:]))[0] == ["pr", "checkout"] else None
    if name != "git":
        return None
    stripped = _strip_globals(_git_words(words))[0]
    sub = stripped[1] if len(stripped) > 1 else ""
    if sub not in ("switch", "checkout"):
        return None
    rest = stripped[2:]
    if "--" in rest or any(w in ("-c", "-C", "-b", "-B", "--orphan", "--create",
                                 "--force-create") or w.startswith(("--create=", "--orphan="))
                           for w in rest):
        return None
    operands = [w for w in rest if not w.startswith("-")]
    if "--detach" in rest or (sub == "switch" and "-d" in rest):
        return f"git {sub} --detach"
    if len(operands) != 1:
        return None
    operand = operands[0]
    if _SPRINT_TICKET_BRANCH.match(operand) and not operand.startswith("origin/"):
        return f"git {sub} {operand}"
    if sub == "checkout" and _DETACHING_OPERAND.match(operand):
        return f"git checkout {operand}"
    return None


def _checkout_sprint_branch(root):
    """The sprint branch the main checkout at `root` has checked out (its `.git/HEAD` names
    it), or None."""
    try:
        head = Path(root, ".git", "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    branch = head[len("ref: refs/heads/"):] if head.startswith("ref: refs/heads/") else ""
    return branch if _SPRINT_BRANCH.match(branch) else None


def _lead_sprint_branch_switch(command, commands, cwd):
    """(what, root, sprint branch) when a command on the line takes a main checkout whose HEAD
    is a sprint branch off it (`_sprint_branch_switch`), else None (#1136). The command's
    directory is resolved as for a subagent's main-checkout mutation (#1134)."""
    for what, root in _main_checkout_commands(command, commands, cwd, _sprint_branch_switch):
        branch = _checkout_sprint_branch(root)
        if branch:
            return what, root, branch
    return None


def _main_checkout_commands(command, commands, cwd, judge):
    """Yield (what, root) for each command on the line that `judge` names (its words give a
    description, or None) and that runs in a main checkout, `root` (#1134, #1136)."""
    if not any(c.words and judge(c.words) for c in commands):
        return
    segments, substitutions = _split(command, False, {}, {})
    line = _LaunchLine(command, commands, segments, substitutions)

    def join(base, word):
        paths = []
        for spelling in line.expand(word)[0]:
            spelling = os.path.expanduser(spelling)
            path = os.path.normpath(spelling if os.path.isabs(spelling)
                                    else os.path.join(base, spelling))
            if path not in paths:
                paths.append(path)
        return paths

    def join_all(bases, word):
        found = []
        for base in bases:
            found += [p for p in join(base, word) if p not in found]
        return found[:64]

    cur_dirs = [os.path.abspath(os.path.expanduser(str(cwd)))]
    dir_stack = []
    for c in commands:
        if not c.words:
            continue
        prefix_dirs = cur_dirs
        for ch in _launch_chdirs(c.prefix) if c.prefix else ():
            prefix_dirs = join_all(prefix_dirs, ch)
        name = os.path.basename(c.words[0])
        if name in ("cd", "pushd"):
            operands = _launch_operands(list(c.words))
            if operands:
                if name == "pushd":
                    dir_stack.append(cur_dirs)
                cur_dirs = join_all(cur_dirs, operands[-1])
            continue
        if name == "popd":
            cur_dirs = dir_stack.pop() if dir_stack else cur_dirs
            continue
        what = judge(c.words)
        if not what:
            continue
        root = _checkout_mutation_root(c, prefix_dirs, line, join)
        if root is not None:
            yield what, root


# The file tools a runtime adapter hands to evaluate_file_write (template ADR 0068).
FILE_WRITE_TOOLS = frozenset({"Edit", "Write", "NotebookEdit", "MultiEdit"})
# Runs of path components (compared in lower case) a file tool may not write: the records
# under .agents/state/, and the hook and permission settings of each runtime. A `.git`
# component is judged by _launch_git_component.
_FILE_WRITE_PROTECTED = (
    ((".agents", "state"), "the agent and launch records under .agents/state/"),
    ((".claude", "settings.json"), "the Claude Code hook and permission settings"),
    ((".claude", "settings.local.json"), "the Claude Code hook and permission settings"),
    ((".agents", "hooks.json"), "the Antigravity hook configuration"),
    # A project may keep its own .cursor/hooks.json (Sprint 79d), which Grok Build still runs.
    ((".cursor", "hooks.json"), "a hook file Grok Build runs"),
    ((".grok", "hooks"), "the Grok Build hook configuration"),
) + tuple(((".grok", name), "the Grok Build configuration") for name in sorted(
    _GROK_PROTECTED_NAMES - {"hooks"})) + (
    ((".agents", "policy"), "the policy code under .agents/policy/"),
)
_FILE_WRITE_REASON = ("The {} agent may not write {} ({}) with {}; the Lead or the maintainer "
                      "makes that change (template ADR 0068).")
_FILE_WRITE_ASK_REASON = ("Writing {} ({}) with {} needs the maintainer's confirmation "
                          "(template ADR 0068).")
_FILE_WRITE_READ_ONLY_REASON = ("The {} agent is read-only and may not write {} with {}; it "
                                "posts its findings with gh pr comment or gh pr review "
                                "--comment (template ADRs 0013 and 0068).")


def _file_write_target(path, cwd=None):
    """What `path` names among the protected targets, or None: the git directory (any
    component that is `.git`, in any case) or a run of _FILE_WRITE_PROTECTED. The path is
    normalized lexically first, so `docs/../.git/config` is judged where it lands; the
    adapter resolves symlinks. A relative path is also judged from `cwd`, the hook's, for
    an entry under `$GROK_HOME` (#1386)."""
    slashed = str(path).replace("\\", "/")
    parts = [p for p in os.path.normpath(slashed).split("/") if p]
    if any(_launch_git_component(part, False) for part in parts):
        return "the git directory (.git)"
    lowered = [p.lower() for p in parts]
    for run, name in _FILE_WRITE_PROTECTED:
        if any(tuple(lowered[i:i + len(run)]) == run for i in range(len(lowered))):
            return name
    if not slashed.startswith("/"):
        if cwd is None:
            return None
        base = os.path.abspath(os.path.expanduser(str(cwd))).replace("\\", "/")
        parts = [p for p in os.path.normpath(base + "/" + slashed).split("/") if p]
    if _grok_home_target(parts, lambda part, name: part.lower() == name):
        return "the Grok Build configuration under $GROK_HOME"
    return _directory_write_target(path, cwd)


def _raise_walk_error(error):
    """os.walk's onerror: a directory that cannot be read is not judged as empty."""
    raise error


def _directory_write_target(path, cwd=None):
    """What a delete of the directory `path` would remove among the protected targets, or
    None (#1403): the first entry inside it, walked top down in sorted order, that is a `.git`
    component or ends a run of _FILE_WRITE_PROTECTED, named as `path` joined with the entry.
    A held `.agents/policy` counts only in the main checkout (_is_main_checkout_policy), as a
    write there does. A directory that is or holds a custom `$GROK_HOME` (_grok_home_target)
    counts as that Grok home (#1543). Links are not followed: the delete removes the link, not
    its target."""
    slashed = os.path.expanduser(str(path).replace("\\", "/"))
    if not slashed.startswith("/") and cwd is not None:
        slashed = os.path.join(os.path.abspath(os.path.expanduser(str(cwd))), slashed)
    top = os.path.normpath(slashed)
    if not os.path.isdir(top):
        return None
    grok_home = "the Grok Build configuration under $GROK_HOME"
    actual = [p for p in top.replace("\\", "/").split("/") if p]

    def same(part, name):
        return part.lower() == name

    if _grok_home_target(actual, same, tree=True):
        return grok_home
    base = [p.lower() for p in actual]
    for current, dirs, files in os.walk(top, onerror=_raise_walk_error):
        dirs.sort()
        rel = os.path.relpath(current, top)
        rel_parts = [] if rel == "." else rel.split(os.sep)
        prefix = base + [p.lower() for p in rel_parts]
        subdirs = set(dirs)
        for name in sorted(dirs + files):
            held = os.path.normpath(os.path.join(str(path), rel, name))
            if name.lower() == ".git":
                return f"a directory holding {held} (the git directory (.git))"
            if name in subdirs and _grok_home_target(actual + rel_parts + [name], same,
                                                  tree=True):
                return f"a directory holding {held} ({grok_home})"
            lowered = prefix + [name.lower()]
            for run, what in _FILE_WRITE_PROTECTED:
                if tuple(lowered[-len(run):]) != run:
                    continue
                if run == (".agents", "policy") and not _is_main_checkout_policy(
                        os.path.join(current, name), cwd):
                    continue
                return f"a directory holding {held} ({what})"
    return None


def evaluate_file_write(tool, path, config=None, agent=None, cwd=None):
    """The Decision for a file tool (`tool`, one of FILE_WRITE_TOOLS) writing `path`.

    It judges a path and a tool, not a shell line (template ADR 0068). `agent` is the agent
    making the call as the runtime reports it (None for the main session). An agent in
    `read_only_agents` may write nothing; any other agent may not write a protected target
    (_file_write_target), and the main session is asked before it does. Every other write
    has no objection, so the runtime's own permission settings decide.
    """
    if config is None:
        config = load_config()
    if agent is not None and agent in config.get("read_only_agents", ["reviewer"]):
        return Decision("deny", _FILE_WRITE_READ_ONLY_REASON.format(agent, path, tool))
    target = _file_write_target(path, cwd)
    if target is None:
        return Decision("allow")
    if target == "the policy code under .agents/policy/":
        if not _is_main_checkout_policy(path, cwd):
            return Decision("allow")
    if agent is None:
        return Decision("ask", _FILE_WRITE_ASK_REASON.format(path, target, tool))
    return Decision("deny", _FILE_WRITE_REASON.format(agent, path, target, tool))


def _verdict_lines(text):
    """`text` with each `\\r` made a `\\n`: GitHub may show a lone carriage return as a line
    break, so a verdict marker after one starts a line for the policy's checks."""
    return text.replace("\r", "\n")


def verdict_records(command, read_file=None):
    """The (verdict, head) pairs a `gh` command posts, for the verdict record."""
    texts, hidden = _posts(command, read_file)
    if hidden:
        return []
    found = []
    for text in map(_verdict_lines, texts):
        verdict, head = REVIEW_VERDICT.search(text), REVIEWED_HEAD.search(text)
        if verdict and head and (verdict.group(1), head.group(1)) not in found:
            found.append((verdict.group(1), head.group(1)))
    return found


# ---- A verdict's criterion table (#1771, #1850) ---------------------------------------------
# A reviewer's REVIEW-VERDICT post is judged by its criterion table when it is posted, so a
# table the merge helper cannot read is refused while the Reviewer can still correct it, in
# every delivery mode. The table is read as scripts/lib/verdicts.py `table_rows` reads it
# (`agent-delivery` Section 3, step 2, the format's home): the header row, its delimiter row,
# then the rows below, every line one that scripts/lib/fences.py `strict_lines` keeps (copied
# below as _strict_lines, a test keeps the readings identical). The checks that refuse read
# every line, wider than the merge helper, so a body the policy allows answers exactly what
# `table_answers` reads. Completeness, an answer for every id of the ticket, stays with gate
# `criteria` of scripts/agent_merge.py: the hook makes no network call.
_VERDICT_TABLE_HEADER = ["Criterion", "Result", "Evidence"]
_VERDICT_RESULTS = ("MET", "PARTIAL", "NOT MET")
_VERDICT_DELIMITER = re.compile(r":?-+:?")
_VERDICT_CRITERION = re.compile(r"AC[1-9]\d*|STORY")
_VERDICT_HTML_COMMENT = re.compile(r"<!--.*?-->")
_VERDICT_LINE_END = re.compile(r"\r\n|\r|\n")
# A line whose first cell names an id or the story, at any indent, its leading `|` optional
# (verdicts.SHORT_ROW, for any result): outside the table, a row the reader skips or refuses.
_VERDICT_ROW = re.compile(r"[ \t]*\|?[ \t]*(?:AC[1-9]\d*|STORY)[ \t]*\|")
# A plain answer line (verdicts.TABLE_LINE and SHORT_LINE), at any indent, any text after it.
_VERDICT_PLAIN = re.compile(r"[ \t]*(?:[-*+][ \t]+)?(AC[1-9]\d*|STORY):[ \t]*"
                            r"(NOT MET|PARTIAL|MET)(?!\w)")
# Each line or cell a reason quotes is cut to this length.
_VERDICT_QUOTE_LIMIT = 80
_VERDICT_TABLE_REASON = (
    "This REVIEW-VERDICT {}. The criterion table is the header row `| Criterion | Result | "
    "Evidence |`, the delimiter row `|---|---|---|`, one row per id of the ticket, such as "
    "`| AC1 | MET | <your evidence> |`, then `| STORY | MET | <your evidence> |`: each result "
    "MET, PARTIAL or NOT MET, each Evidence cell filled, each line starting with `|` at most "
    "three spaces in, outside code, and an APPROVE marks every row MET (agent-delivery Section "
    "3, step 2). Write the corrected verdict to the body file and post it once more with the "
    "same command.")
# scripts/lib/fences.py, for _strict_lines: a fence opener, what may stand before a block's
# text, and the HTML blocks that run past a blank line with their end marks.
_FENCE_OPENER = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
_FENCE_CONTAINER = re.compile(r"^(?:[ \t]*(?:>|[-+*](?=[ \t]|$)|\d{1,9}[.)](?=[ \t]|$)))*[ \t]*")
_FENCE_HTML_RAW = tuple(
    (re.compile(start, re.IGNORECASE), re.compile(end, re.IGNORECASE)) for start, end in (
        (r"<(?:pre|script|style|textarea)(?:[\s>]|$)", r"</(?:pre|script|style|textarea)>"),
        (r"<!--", r"-->"), (r"<\?", r"\?>"), (r"<!\[CDATA\[", r"\]\]>"), (r"<![A-Za-z]", r">")))
_FENCE_BLANK = "blank"


def _fence_end(lines, start, prefix, fence):
    """scripts/lib/fences.py `_fence_end`: the last line of a fence, read strictly."""
    last = len(lines) - 1
    if prefix.strip(" ") or len(prefix) > 3:
        return last
    closer = re.compile(rf" {{{len(prefix)},3}}{re.escape(fence[0])}{{{len(fence)},}}[ \t]*")
    for at in range(start + 1, len(lines)):
        if closer.fullmatch(lines[at]):
            return at
        if lines[at].strip() and len(lines[at]) - len(lines[at].lstrip(" ")) < len(prefix):
            return last
    return last


def _in_html_comment(line, inside):
    """scripts/lib/fences.py `_in_comment`: whether an HTML comment is open after `line`."""
    at = 0
    while True:
        at = line.find("-->" if inside else "<!--", at)
        if at < 0:
            return inside
        at, inside = at + (3 if inside else 4), not inside


def _strict_lines(body):
    """scripts/lib/fences.py `strict_lines`: the lines of `body` outside every fence and HTML
    GitHub may hide or show as code (fail closed)."""
    lines, out, at = _VERDICT_LINE_END.split(body or ""), [], 0
    comment, block = False, None
    while at < len(lines):
        line = lines[at]
        at += 1
        if comment:
            comment = _in_html_comment(line, True)
            continue
        if block is not None:
            if (not line.strip()) if block is _FENCE_BLANK else block.search(line):
                block = None
            comment = _in_html_comment(line, False)
            continue
        prefix = line[:_FENCE_CONTAINER.match(line).end()]
        content = line[len(prefix):]
        opener = _FENCE_OPENER.match(content)
        if opener:
            at = _fence_end(lines, at - 1, prefix, opener.group(2)) + 1
            continue
        comment = _in_html_comment(line, False)
        if content.startswith("<!--"):
            continue
        if content.startswith("<"):
            block = next((end for begin, end in _FENCE_HTML_RAW if begin.match(content)),
                         _FENCE_BLANK)
            if block is not _FENCE_BLANK and block.search(content, 1):
                block = None
            continue
        if not comment:
            out.append(line)
    return out


def _table_cells(line):
    """scripts/lib/verdicts.py `table_line`: the stripped cells of a line of the table, `\\|`
    read as `|`, or None for a line more than three spaces in, or not starting and ending
    with `|`."""
    if len(line) - len(line.lstrip(" ")) > 3 or line.lstrip(" ").startswith("\t"):
        return None
    text = line.strip()
    if not text.startswith("|"):
        return None
    found, cell, at = [], [], 1
    while at < len(text):
        char = text[at]
        if char == "\\" and at + 1 < len(text):
            following = text[at + 1]
            cell.append(following if following == "|" else char + following)
            at += 2
            continue
        if char == "|":
            found.append("".join(cell).strip())
            cell = []
        else:
            cell.append(char)
        at += 1
    return None if "".join(cell).strip() or not found else found


def _table_shown(lines):
    """scripts/lib/verdicts.py `shown`: whether `_strict_lines` keeps each line starting with
    `|` (False for the others), each read with a mark and its index after it."""
    def piped(line):
        return line.strip().startswith("|")
    marked = [f"{line}\x00{at}" if piped(line) else line for at, line in enumerate(lines)]
    kept = {int(line.rsplit("\x00", 1)[1]) for line in _strict_lines("\n".join(marked))
            if piped(line) and "\x00" in line}
    return [at in kept for at in range(len(lines))]


def _table_evidence(cell):
    """An evidence cell, `""` when it is empty, `-`, or holds only HTML comments."""
    return "" if _VERDICT_HTML_COMMENT.sub("", cell).strip() in ("", "-") else cell


def _verdict_tables(text):
    """(lines, tables) of `text`: each table is (the header's index, [(index, cells)] of each
    line right below its delimiter, up to the first line that is no table line)."""
    lines = _VERDICT_LINE_END.split(text or "")
    visible, tables, at = _table_shown(lines), [], 0
    while at + 1 < len(lines):
        header, delimiter = _table_cells(lines[at]), _table_cells(lines[at + 1])
        if not (visible[at] and visible[at + 1] and header == _VERDICT_TABLE_HEADER
                and delimiter is not None and len(delimiter) == len(_VERDICT_TABLE_HEADER)
                and all(_VERDICT_DELIMITER.fullmatch(cell) for cell in delimiter)):
            at += 1
            continue
        start, rows = at, []
        at += 2
        while at < len(lines) and visible[at]:
            row = _table_cells(lines[at])
            if row is None:
                break
            rows.append((at, row))
            at += 1
        tables.append((start, rows))
    return lines, tables


def verdict_table_rows(text):
    """(id, result, evidence) of each row of the criterion table in `text`, as
    scripts/lib/verdicts.py `table_rows` reads them (a test keeps the two identical)."""
    return [(row[0], row[1], _table_evidence(row[2])) for _, rows in _verdict_tables(text)[1]
            for _, row in rows if len(row) == len(_VERDICT_TABLE_HEADER)
            and _VERDICT_CRITERION.fullmatch(row[0]) and row[1] in _VERDICT_RESULTS]


def _quoted(text):
    text = text.strip()
    return text if len(text) <= _VERDICT_QUOTE_LIMIT else text[:_VERDICT_QUOTE_LIMIT] + "..."


def verdict_table_problems(text):
    """Why the criterion table of the verdict in the posted `text` is refused, each a phrase
    after "This REVIEW-VERDICT"; empty for a post without a verdict line, and for a verdict
    without a table and without a plain answer line (#1850)."""
    verdict = REVIEW_VERDICT.search(_verdict_lines(text or ""))
    if not verdict:
        return []
    lines, tables = _verdict_tables(text)
    problems, inside = [], set()
    for start, rows in tables:
        inside.update((start, start + 1))
        story = False
        for at, row in rows:
            inside.add(at)
            line = _quoted(lines[at])
            story |= row[0] == "STORY"
            if len(row) != len(_VERDICT_TABLE_HEADER):
                problems.append(f"has the table row `{line}` with {len(row)} cells, not three")
            elif not _VERDICT_CRITERION.fullmatch(row[0]):
                problems.append(f"has the table row `{line}`, whose first cell is no id "
                                f"(AC<n> or STORY)")
            elif row[1] not in _VERDICT_RESULTS:
                problems.append(f"answers {row[0]} `{_quoted(row[1])}`, which is no result")
            elif not _table_evidence(row[2]):
                problems.append(f"gives {row[0]} an empty Evidence cell")
            elif verdict.group(1) == "APPROVE" and row[1] != "MET":
                problems.append(f"is an APPROVE whose table marks {row[0]} {row[1]}")
        if not story:
            problems.append("has a criterion table with no STORY row")
    for at, line in enumerate(lines):
        if at in inside:
            continue
        if _VERDICT_ROW.match(line):
            problems.append(f"holds the criterion row `{_quoted(line)}` outside the criterion "
                            f"table: under another header, under none, or where GitHub shows "
                            f"it as code")
        plain = _VERDICT_PLAIN.match(line)
        if plain:
            problems.append(f"answers {plain.group(1)} in the plain line `{_quoted(line)}`: "
                            f"keep the table only")
    return problems


# ---- Posted text (template ADR 0014, amendment) ---------------------------------------------
# One parser turns a `gh` command into the exact text it posts, or says why it cannot (#150):
# the verdict checks, the verdict record, and the hidden-post denial all use it, so what is
# judged is what is recorded is what gh posts. It accepts an allowlist of posting forms: a
# literal `--body`/`-b` (and the title or notes), a body file read from a literal path or a
# heredoc, in every spelling gh's flag parser accepts (`--body-file P`, `--body-file=P`, `-F P`,
# `-FP`, `-F=P`, inside a short-flag group). Every other way to supply the text is denied for
# every caller: the editor, options that take the text from elsewhere (`--fill`, `--template`,
# `--recover`, `--generate-notes`, `--notes-from-tag`), a `gh api` text field the policy cannot
# read (an expansion, a substitution, a path that is not literal or readable, standard input
# without a quoted heredoc), and a GraphQL mutation that sets a text field or whose query or
# variables the policy cannot read. A readable `gh api` text field is judged like `--body`: the
# verdict checks read its text, and the rules above decide the rest (merges and refs ask).
# The markers below appear only in the commands _commands(..., mark=True) builds for this
# parser; both start with `$`, so a word that holds one counts as expanded.
_SUBSTITUTED = "$__policy_substitution__"
_EXPANDED_HEREDOC = "$__policy_expanded_heredoc__"
_TEXT, _FILE, _EDITOR, _ELSEWHERE = "text", "file", "editor", "elsewhere"
_COMMENT_LETTERS = {"b": _TEXT, "F": _FILE, "e": _EDITOR}
# Per posting subcommand: the short letters that supply text, and its other short letters that
# take a value (so the rest of a group such as `-Bdev` is not read as more letters). An
# unknown letter counts as a flag, which reads more of a group as letters, never less.
_POSTING = {
    ("pr", "comment"): (_COMMENT_LETTERS, ""),
    ("issue", "comment"): (_COMMENT_LETTERS, ""),
    ("pr", "review"): ({"b": _TEXT, "F": _FILE}, ""),
    ("pr", "create"): ({"b": _TEXT, "F": _FILE, "t": _TEXT, "e": _EDITOR, "f": _ELSEWHERE,
                        "T": _ELSEWHERE}, "aBHlmpr"),
    ("issue", "create"): ({"b": _TEXT, "F": _FILE, "t": _TEXT, "e": _EDITOR, "T": _ELSEWHERE},
                          "almp"),
    ("pr", "edit"): ({"b": _TEXT, "F": _FILE, "t": _TEXT}, "Bm"),
    ("issue", "edit"): ({"b": _TEXT, "F": _FILE, "t": _TEXT}, "m"),
    ("release", "create"): ({"n": _TEXT, "F": _FILE, "t": _TEXT}, ""),
    ("release", "edit"): ({"n": _TEXT, "F": _FILE, "t": _TEXT}, ""),
    ("pr", "close"): ({"c": _TEXT}, ""),
    ("pr", "reopen"): ({"c": _TEXT}, ""),
    ("issue", "close"): ({"c": _TEXT}, "r"),
    ("issue", "reopen"): ({"c": _TEXT}, ""),
    ("pr", "merge"): ({"b": _TEXT, "F": _FILE, "t": _TEXT}, "A"),
    ("discussion", "comment"): ({"b": _TEXT, "F": _FILE}, ""),
    ("discussion", "create"): ({"b": _TEXT, "F": _FILE, "t": _TEXT}, "cl"),
    ("discussion", "edit"): ({"b": _TEXT, "F": _FILE, "t": _TEXT}, "c"),
}
_LONG_ROLES = {"--body": _TEXT, "--title": _TEXT, "--notes": _TEXT, "--subject": _TEXT,
               "--body-file": _FILE, "--notes-file": _FILE, "--editor": _EDITOR,
               "--fill": _ELSEWHERE, "--fill-first": _ELSEWHERE, "--fill-verbose": _ELSEWHERE,
               "--template": _ELSEWHERE, "--recover": _ELSEWHERE,
               "--generate-notes": _ELSEWHERE, "--notes-from-tag": _ELSEWHERE}
# `--comment` is the text of a close or reopen comment; on `gh pr review` it is a flag.
_COMMENT_TEXT = {("pr", "close"), ("pr", "reopen"), ("issue", "close"), ("issue", "reopen")}
# The option each short letter or alias stands for, so a repeated option keeps its last value.
_OPTION_NAMES = {"b": "--body", "F": "--body-file", "t": "--title", "n": "--notes",
                 "c": "--comment", "--notes-file": "--body-file", "--subject": "--title"}
# `gh api` fields (or JSON keys of `--input`) that carry free text: a key, or one of its
# bracketed parts (`comments[][body]`), equal to one of these or ending in `_<one>`
# (`commit_message`). Names, ids, refs, flags, and settings are not text.
_API_TEXT_FIELDS = {"body", "title", "message", "description", "notes", "text", "content",
                    "summary", "comment", "query"}
_GRAPHQL_NAME = re.compile(r"[_A-Za-z][_0-9A-Za-z]*")
_GRAPHQL_LINE_END = re.compile(r"[\r\n]")
# A `$` the shell expands: a parameter, `${`, `$(`, `$((`, and `$'...'` or `$"..."` quoting.
_EXPANSION_START = re.compile(r"""[A-Za-z_0-9{(@*#?$!'"-]""")
_DIRECTORY_CHANGES = {"cd", "pushd", "popd"}


def _posts(command, read_file):
    """(texts, None): the exact texts the `gh` commands in `command` post; or ([], why) when
    the policy cannot read one of them."""
    commands = _commands(command, mark=True)
    texts = []
    for c in commands:
        if c.words[0] == "gh":
            found, reason = _Post(c, commands, read_file).parse()
            if reason:
                return [], reason.replace(_SUBSTITUTED, "$(...)")
            texts.extend(found)
    return texts, None


def _hidden_posts(command, read_file):
    """How many `gh` commands in `command` post a text the policy cannot read (#1229)."""
    commands = _commands(command, mark=True)
    return sum(1 for c in commands
               if c.words[0] == "gh" and _Post(c, commands, read_file).parse()[1])


def _sole_post(command, read_file=None):
    """The place of the one word the shell expands on a line that is one `gh` command and
    nothing else: the word that holds the value of the text option it posts (`--body "$V"`,
    `--body="$(cat f)"`), counted among the command's words; else None (#1800).

    On such a line the substitutions all stand inside that value, so they are no other
    command of the line (the compound-line sentence, _COMPOUND_FORM, is left out, and
    gate_on_stop.stated_parts reads the line as one command), and the allowlist's objection
    to that word is the hidden body's own, not another one (_plain_command). Anything else
    is None, so nothing is excused: a second command, a wrapper or an assignment before
    `gh`, a redirection, another word that expands, or a line the policy cannot read."""
    segments, _, reason = _plain_line(command)
    if reason or len(segments) != 1:
        return None
    lexed = _lex(segments[0])
    commands = _commands(command, mark=True)
    c = commands[0] if commands else None
    if (lexed is None or c is None or c.prefix or not lexed or lexed[0][0] != "gh"
            or [word[0] for word in lexed] != list(c.words)
            or any(not quoted and not expands and text in _REDIRECTIONS
                   for text, expands, _, quoted in lexed)):
        return None
    post = _Post(c, commands, read_file)
    post.parse()
    place = post.expanded_text
    if place is None or any(word[1] for k, word in enumerate(lexed) if k != place):
        return None
    return place


def _word_shapes(raw):
    """Per word of _shell_words(raw): (expands, shape, quoted), or None when it cannot parse.

    `expands` is True when the shell expands part of the word (a parameter, a substitution,
    `$'...'`, a brace expansion). `shape` is the word with each quoted or escaped character
    replaced by `q`, so operators such as `<` are found only where the shell sees them. An
    unquoted `$` that a quoted character follows (the `$` of `$"..."`, or `$\\x`) expands
    nothing and is written `q` too, so a `$` in a shape always stands unquoted before an
    unquoted character or at the end; `$'...'` leaves no `$` (review of PR #1033).
    `quoted` is True when any part of the word is quoted or escaped.
    """
    words = _lex(raw)
    return None if words is None else [word[1:] for word in words]


# The placeholders gh fills in a typed `-F` value that does not start with `@` (`gh api
# --help`), from GH_REPO or the current repository and branch. `-f` and file contents are
# sent as is.
_GH_API_PLACEHOLDER = re.compile(r"\{(?:owner|repo|branch)\}")


def _api_text_field(key, graphql=False):
    """True when the `gh api` field or JSON key `key` carries free text. A camelCase name counts
    by its last word (`commitBody`). In GraphQL, `query` is the document, not text."""
    fields = _API_TEXT_FIELDS - {"query"} if graphql else _API_TEXT_FIELDS
    for part in filter(None, re.split(r"[\[\]]", key)):
        part = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", part).lower()
        if part in fields or part.rpartition("_")[2] in fields:
            return True
    return False


def _json_keys(text):
    """Every key at any depth of the JSON document `text` (escapes decoded), or None."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    keys, stack = [], [data]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            keys.extend(item)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return keys


def _json_values(data, name):
    """Every string under the key `name` at any depth of decoded JSON."""
    found, stack = [], [data]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            found.extend(value for key, value in item.items()
                         if key == name and isinstance(value, str))
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return found


# A contents API endpoint, as the contents write rule reads it (#410, #440).
_CONTENTS_ENDPOINT = re.compile(r"(^|/)repos/[^/\s]+/[^/\s]+/contents(/|\?|$)")


def _input_branches(command, read_file):
    """The `branch` values that the contents writes in `command` send in a JSON `--input` the
    policy reads (#440); an input it cannot read is denied as a hidden post (_posts)."""
    commands = _commands(command, mark=True)
    found = []
    for c in commands:
        if c.words[0] == "gh":
            post = _Post(c, commands, read_file)
            post.parse()
            found.extend(post.branches)
    return found


def _json_texts(data):
    """Every string under a text key (`_api_text_field`) at any depth of decoded JSON."""
    texts, stack = [], [(data, False)]
    while stack:
        item, text = stack.pop()
        if isinstance(item, dict):
            stack.extend((value, text or _api_text_field(key)) for key, value in item.items())
        elif isinstance(item, list):
            stack.extend((value, text) for value in item)
        elif text and isinstance(item, str):
            texts.append(item)
    return texts


def _graphql_names(document):
    """The names of a GraphQL document outside its strings and comments, as (name, keyed)
    pairs where `keyed` is True when a `:` follows the name (an argument, an input field, a
    variable, or an alias); a leading `{` counts as a name. None when a string is unterminated.

    Strings are skipped by GraphQL's own escape rules (`\\"` does not end one), so neither an
    escape nor a keyword inside a string changes what is found.
    """
    names, i, n = [], 0, len(document)
    while i < n:
        if document.startswith('"""', i):
            j = i + 3
            while j < n and not (document.startswith('"""', j) and document[j - 1] != "\\"):
                j += 1
            if j >= n:
                return None
            i = j + 3
        elif document[i] == '"':
            j = i + 1
            while j < n and document[j] not in '"\r\n':
                j += 2 if document[j] == "\\" else 1
            if j >= n or document[j] != '"':
                return None
            i = j + 1
        elif document[i] == "#":
            i = _graphql_comment_end(document, i)
        elif document[i] == "{" and not names:
            names.append(("{", False))
            i += 1
        else:
            match = _GRAPHQL_NAME.match(document, i)
            if not match:
                i += 1
                continue
            i = j = match.end()
            # Whitespace, commas, and comments may stand between a name and its `:`.
            while j < n and (document[j] in " \t\r\n,﻿" or document[j] == "#"):
                if document[j] == "#":
                    j = _graphql_comment_end(document, j)
                else:
                    j += 1
            names.append((match.group(), j < n and document[j] == ":"))
    return names


def _graphql_comment_end(document, start):
    """The index where the `#` comment at `start` ends: GraphQL's LineTerminator is `\\n`,
    `\\r`, or `\\r\\n`, so the comment ends at the first `\\r` or `\\n` (or the end)."""
    match = _GRAPHQL_LINE_END.search(document, start)
    return match.start() if match else len(document)


def _graphql_read(document):
    """True when a GraphQL document provably only reads: it starts with `query`, `fragment`, or
    `{`, and no name outside its strings and comments is `mutation` or `subscription`."""
    names = [name for name, _ in _graphql_names(document) or []]
    return (bool(names) and names[0] in ("query", "fragment", "{")
            and not {"mutation", "subscription"} & set(names))


def _graphql_text_argument(document):
    """The first text field a GraphQL document sets (a keyed name such as `body:` or
    `commitBody:`), "" when it sets none, or None when the policy cannot parse it."""
    names = _graphql_names(document)
    if names is None:
        return None
    return next((name for name, keyed in names if keyed and _api_text_field(name, True)), "")


class _Post:
    """The text one `gh` command (`c`) on the line (`commands`) posts."""

    def __init__(self, c, commands, read_file):
        self.c, self.commands, self.read_file = c, commands, read_file
        self.words = list(c.words)
        shapes = _word_shapes(c.raw)
        self.unparsed = shapes is None
        if self.unparsed:
            shapes = [(True, "q", True)] * len(self.words)  # every word is hidden
        self.shapes = shapes[len(shapes) - len(self.words):]
        self.xargs = any(Path(t).name == "xargs" for t in c.prefix)
        self.branches = []  # the `branch` values of a contents write's JSON input (#440)
        # The place among `words` of the word that holds a text option's value the shell
        # expands (`--body "$V"`), once parse() found one (#1800, _sole_post).
        self.expanded_text = None
        self.places = []

    def parse(self):
        """(texts, None), or ([], why the posted text cannot be read)."""
        # gh parses every option word, those before the subcommand too (`gh pr -F x comment`).
        path, positions = _gh_command(self.words[1:])
        unknown = _gh_unknown(path)
        if unknown:
            return [], unknown
        args = [arg for k, arg in enumerate(zip(self.words[1:], self.shapes[1:]))
                if k not in positions]
        self.places = [k + 1 for k in range(len(self.words) - 1) if k not in positions]
        if path == ["api"]:
            texts, reason = self.api(args)
        elif tuple(path) not in _POSTING:
            return [], None
        elif self.xargs:
            return [], "xargs adds arguments the policy cannot see"
        else:
            texts, reason = self.options(tuple(path), args)
        # Words the policy cannot parse may hold options it did not see (#156).
        if self.unparsed and not reason:
            return [], "the policy cannot parse its words"
        return texts, reason

    def options(self, key, args):
        letters, value_letters = _POSTING[key]
        long_roles = dict(_LONG_ROLES, **({"--comment": _TEXT} if key in _COMMENT_TEXT else {}))
        found, i = {}, 0
        while i < len(args):
            word, shape = args[i]
            i += 1
            if word == "--":
                break
            if word.startswith("--"):
                name, eq, value = word.partition("=")
                if name == "--repo":
                    i += 0 if eq else 1
                    continue
                role = long_roles.get(name)
                if role is None:
                    continue
                option = name
            elif word.startswith("-") and len(word) > 1:
                # A group such as `-cF path`: the first letter that takes a value takes the
                # rest of the word (after an optional `=`), or the next word.
                role = option = None
                for k, letter in enumerate(word[1:], 1):
                    if letter in letters or letter in value_letters or letter == "R":
                        role, option, value = letters.get(letter), "-" + letter, word[k + 1:]
                        break
                if option is None:
                    continue
                value, eq = value[1:] if value.startswith("=") else value, bool(value)
                if role is None:  # a value letter that supplies no text (`-R`, `-B`)
                    i += 0 if eq else 1
                    continue
            else:
                continue
            if role == _EDITOR:
                return [], f"{option} has an editor write the text"
            if role == _ELSEWHERE:
                return [], f"{option} takes the text from elsewhere"
            at = i - 1  # the word that holds the value: the option's own, or the next
            if not eq:
                if i >= len(args):
                    return [], f"{option} without a value"
                value, shape = args[i]
                at = i
                i += 1
            name = _OPTION_NAMES.get(option[1:] if len(option) == 2 else option, option)
            found[_OPTION_NAMES.get(name, name)] = (role, option, value, shape, at)
        texts = []
        for role, option, value, shape, at in found.values():
            if role == _TEXT:
                if shape[0]:
                    self.expanded_text = self.places[at]
                    return [], f"{option} holds a substitution or expansion"
                texts.append(value)
                continue
            text, reason = self.source(value, shape)
            if reason:
                return [], reason
            if text is not None:
                texts.append(text)
        return texts, None

    def api(self, args):
        """(texts, None) for a `gh api` call: the text fields it writes, read like `--body`
        (a literal `-f`/`-F` value, an `-F key=@<literal path>` file or heredoc, the strings
        under text keys of a readable JSON `--input`, escapes decoded); else ([], why)."""
        method, fields, inputs, endpoint, i = None, [], [], None, 0
        while i < len(args):
            word, shape = args[i]
            i += 1
            if word.startswith("--"):
                name, eq, value = word.partition("=")
                if name in {"--method", "--field", "--raw-field", "--input"} | _GH_API_VALUE_OPTIONS:
                    if not eq:
                        if i >= len(args):
                            return [], f"gh api {name} without a value"
                        value, shape = args[i]
                        i += 1
                    if name == "--method":
                        method = value.upper()
                    elif name == "--input":
                        inputs.append((value, shape))
                    elif name in ("--field", "--raw-field"):
                        fields.append((value, shape, name == "--field"))
            elif word.startswith("-") and len(word) > 1:
                for k, letter in enumerate(word[1:], 1):
                    if letter in _GH_API_VALUE_LETTERS + "fF":
                        value = word[k + 1:]
                        value = value[1:] if value.startswith("=") else value
                        if not word[k + 1:]:
                            if i >= len(args):
                                return [], f"gh api -{letter} without a value"
                            value, shape = args[i]
                            i += 1
                        if letter == "X":
                            method = value.upper()
                        elif letter in "fF":
                            fields.append((value, shape, letter == "F"))
                        break
            elif endpoint is None:
                endpoint = word
        if self.xargs and method != "GET":
            return [], "xargs adds arguments the policy cannot see"
        if (method or ("POST" if fields or inputs else "GET")) == "GET":
            return [], None
        if endpoint == "graphql":
            return self.graphql(fields, inputs)
        texts = []
        for field, shape, typed in fields:
            key, _, value = field.partition("=")
            if "$" in key or "`" in key:
                return [], f"the gh api field name {key} is not literal"
            if not _api_text_field(key):
                continue
            if shape[0]:
                return [], f"the gh api field {key} holds a substitution or expansion"
            if typed and not value.startswith("@") and _GH_API_PLACEHOLDER.search(value):
                return [], (f"gh fills {{owner}}, {{repo}}, and {{branch}} in the -F value of "
                            f"{key}; use -f/--raw-field, which sends it as is")
            if not (typed and value.startswith("@")):
                texts.append(value)  # `-f` sends its value as is; `-F` too, unless filled above
                continue
            text, reason = self.source(value[1:], shape)
            if reason:
                return [], reason
            if text is not None:
                texts.append(text)
        for path, shape in inputs:
            text, reason = self.source(path, shape, required=True)
            if reason:
                return [], reason
            try:
                data = json.loads(text)
            except ValueError:
                return [], f"the gh api input {path} is not JSON"
            texts.extend(_json_texts(data))
            if endpoint is not None and _CONTENTS_ENDPOINT.search(endpoint):
                self.branches.extend(_json_values(data, "branch"))
        return texts, None

    def graphql(self, fields, inputs):
        """([], None) for a GraphQL call that cannot carry post text: every query it sends is
        provably a read, or it is a mutation whose query and variables the policy reads and
        that sets no text field. Else ([], why). The ask rules still judge merges and refs."""
        queries, variables, keys = [], [], []
        for field, shape, _ in fields:
            key, _, value = field.partition("=")
            if key != "query":
                variables.append((key, value, shape))
                continue
            if shape[0]:
                return [], "the GraphQL query holds a substitution or expansion"
            if value.startswith("@"):
                value, reason = self.source(value[1:], shape, required=True)
                if reason:
                    return [], reason
            queries.append(value)
        for path, shape in inputs:
            text, reason = self.source(path, shape, required=True)
            if reason:
                return [], reason
            try:
                query = json.loads(text).get("query")
            except (ValueError, AttributeError):
                query = None
            if not isinstance(query, str):
                return [], f"the GraphQL input {path} holds no query the policy can read"
            queries.append(query)
            keys.extend(_json_keys(text))  # `variables` and its keys, escapes decoded
        if not queries:
            return [], "the GraphQL call holds no query the policy can read"
        if all(_graphql_read(query) for query in queries):
            return [], None
        for query in queries:
            name = _graphql_text_argument(query)
            if name is None:
                return [], "the GraphQL query cannot be parsed"
            if name:
                return [], f"the GraphQL mutation sets the text field {name}"
        for key in keys:
            if _api_text_field(key, graphql=True):
                return [], f"the GraphQL variable {key} is a text field"
        for key, value, shape in variables:
            if "$" in key or "`" in key:
                return [], f"the GraphQL variable name {key} is not literal"
            if _api_text_field(key, graphql=True):
                return [], f"the GraphQL variable {key} is a text field"
            if shape[0]:
                return [], f"the GraphQL variable {key} holds a substitution or expansion"
            if value.startswith("@"):
                _, reason = self.source(value[1:], shape, required=True)
                if reason:
                    return [], reason
        return [], None

    def source(self, path, shape, required=False):
        """(text, None) for the body source `path` (a word of shape `shape`), or (None, why).

        Without a reader the text of a literal file is unknown (None) but not denied, unless
        the call is judged by its content (`required`).
        """
        if path == "-":
            return self.stdin()
        reason = self.file(path, shape)
        if reason:
            return None, reason
        text = self.read_file(path) if self.read_file is not None else None
        if text is None and required:
            return None, f"the file {path} cannot be read"
        return text, None

    def file(self, path, shape):
        """Why the file `path` (a word of shape `shape`) does not show the text gh posts."""
        if shape[0] or any(ch in path for ch in "$`<>") or path.startswith("~"):
            return f"the path {path} is not literal"
        if os.path.normpath(path).startswith(("/dev/", "/proc/")):
            return f"the path {path} is not a regular file"
        if not os.path.isabs(path) and self.changes_directory():
            return f"the relative path {path} follows a directory change"
        if self.read_file is not None and self.read_file(path) is None:
            return f"the file {path} cannot be read"
        # Another command on the line may write the file before gh reads it (`> body.md`).
        name = Path(path).name
        if any(o is not self.c and any(Path(w.lstrip("0123456789<>&|")).name == name
                                       for w in o.words)
               for o in self.commands):
            return f"the same command line also uses {path}"
        return None

    def changes_directory(self):
        return (any(o.words[0] in _DIRECTORY_CHANGES for o in self.commands)
                or any(t.startswith(("-C", "-D", "--chdir")) for t in self.c.prefix))

    def stdin(self):
        """(text, None) when standard input is one heredoc or here-string the policy reads
        exactly, else (None, why)."""
        sources = []
        for k, (word, (expands, shape, quoted)) in enumerate(zip(self.words, self.shapes)):
            if shape.startswith("<<<"):
                content = (expands if len(word) > 3
                           else self.shapes[k + 1][0] if k + 1 < len(self.shapes) else True)
                if content:
                    return None, "the here-string holds a substitution or expansion"
                text = word[3:] if len(word) > 3 else self.words[k + 1]
                sources.append(text + "\n")
            elif shape.startswith("<<"):
                if not quoted and _EXPANDED_HEREDOC in self.words:
                    return None, "the heredoc body holds a substitution or expansion"
                sources.append(None)
            elif re.search(r"(?<!<)<(?!<)", shape):
                return None, "standard input comes from a file redirection"
        if not sources:
            return None, "the body comes from standard input"
        if len(sources) > 1:
            return None, "standard input is redirected more than once"
        if sources[0] is not None:
            return sources[0], None
        if len(self.c.heredocs) != 1 or self.c.heredocs[0] is None:
            return None, "the heredoc does not end on an exact delimiter line"
        return self.c.heredocs[0], None


# ---- Read-only agents (template ADR 0013) ---------------------------------------------------
# Ported from astro-foundation-core (PR #534). These checks judge what each `gh` and `git`
# command does; the allowlist below (template ADR 0016) judges every other command and the
# shell around them. An agent that reads untrusted PR text may read and comment, never write
# to the repository or to GitHub.

_GH_READS = {("pr", "view"), ("pr", "diff"), ("pr", "checks"), ("pr", "list"), ("pr", "status"),
             ("pr", "comment"), ("issue", "view"), ("issue", "list"), ("repo", "view"),
             ("run", "view"), ("run", "list"), ("auth", "status"), ("alias", "list"),
             ("label", "list")}
# Commands without subcommands that only print.
_GH_TOP_READS = {"version", "help"}
_GH_API_VALUE_OPTIONS = {"--jq", "--template", "--header", "--hostname", "--preview", "--cache"}
_GH_API_FLAGS = {"--paginate", "--slurp", "--include", "--silent", "--verbose"}
_GH_API_VALUE_LETTERS = "HqtpX"
# Every `git help -a` command that only reads refs, objects, the index, config, or remotes and
# prints to stdout (#129). Left out on purpose, because they can write refs, the index, config,
# objects, worktrees, remotes, or files, or run a program: branch, tag, symbolic-ref,
# hash-object, fsck (--lost-found), bisect, format-patch, merge-tree (but for its one form
# below), help, difftool, and every porcelain or plumbing command that changes the repository.
_GIT_READS = {"fetch", "show", "log", "diff", "status", "rev-parse", "rev-list", "merge-base",
              "range-diff", "cat-file", "ls-files", "ls-tree", "patch-id", "blame", "describe",
              "grep", "annotate", "shortlog", "name-rev", "show-ref", "for-each-ref",
              "diff-tree", "diff-files", "diff-index", "whatchanged", "show-branch", "cherry",
              "ls-remote", "count-objects", "verify-commit", "verify-tag", "verify-pack",
              "show-index", "get-tar-commit-id", "check-attr", "check-ignore", "check-mailmap",
              "check-ref-format", "var", "column", "stripspace", "fmt-merge-msg",
              "request-pull", "version"}
# Subcommands that only read in the forms listed (the first argument, or none). `remote`,
# `notes`, `reflog`, and `config` have their own checks below.
_GIT_READ_FORMS = {
    "worktree": {"list"},
    "stash": {"list", "show"},
}
_GIT_REMOTE_READS = {None, "show", "get-url"}
_GIT_NOTES_READS = {None, "list", "show"}
# Any other first argument of `git reflog` is a ref or an option of `git reflog show`.
_GIT_REFLOG_WRITES = {"expire", "delete", "drop", "write"}
# `git config` reads: one of the actions, and only these options (every argument is checked).
_GIT_CONFIG_ACTIONS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color",
                       "--get-colorbool", "--list", "-l"}
_GIT_CONFIG_FLAGS = {"--show-origin", "--show-scope", "--name-only", "--null", "-z", "--local",
                     "--global", "--system", "--worktree"}
_GIT_CONFIG_SUBCOMMAND_FLAGS = {"--all", "--regexp", "--show-names"}
# `git tag` lists (#173): only these options, spelled in full. The first set puts git in list
# mode, so every other word is a pattern; the value options take `=<v>` or the next word.
_GIT_TAG_LIST_OPTIONS = {"-l", "--list", "--points-at", "--contains", "--no-contains",
                         "--merged", "--no-merged"}
_GIT_TAG_VALUE_OPTIONS = {"--points-at", "--contains", "--no-contains", "--merged",
                          "--no-merged", "--sort", "--format"}
_GIT_TAG_COUNT = re.compile(r"-n\d*\Z")  # `-n<num>`, which also lists
# `git merge-tree --write-tree <ref> <ref>` (#1240): only these options, spelled in full. The
# first is required; the others change what is printed. `--merge-base` takes `=<ref>` only.
_GIT_MERGE_TREE_FLAGS = {"--write-tree", "--name-only", "--messages", "--no-messages"}
# A revision `git merge-tree` may name: a ref, a commit id, or one with `~N` or `^N`. It starts
# with a letter, digit, or `_`, so it is no option and no absolute or home path, and holds no
# `..` (a range, or a path that leaves the repository), `:`, `@`, brace, or empty component.
_GIT_REVISION = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.~^/-]*\Z")
# Global options a read-only agent may pass, from _GIT_GLOBAL_OPTIONS: `-C <dir>`, and flags
# that change no config. Every other one (`-c`, `--config-env`, `--git-dir`, `--work-tree`,
# `--namespace`, `--exec-path=<path>`, ...) overrides configuration and is denied.
_GIT_GLOBAL_FLAGS = frozenset(
    o for o, (_, read_only) in _GIT_GLOBAL_OPTIONS.items() if read_only == "passes")
# Global options that print and exit (with `=<path>`, `--exec-path` sets the path instead).
_GIT_PRINT_OPTIONS = frozenset(
    o for o, (_, read_only) in _GIT_GLOBAL_OPTIONS.items() if read_only == "prints")
# Builtins that set, export, or unset a variable, change shell options, aliases, or command
# lookup, or run text the policy cannot see. On a line that runs git or gh, a read-only agent
# may use none of them, whatever the variable's name (`printf` only with `-v`).
_ENVIRONMENT_BUILTINS = {"export", "declare", "typeset", "readonly", "local", "unset", "set",
                         "shopt", "alias", "source", ".", "eval", "enable", "builtin", "hash",
                         "read", "readarray", "mapfile", "getopts"}
# The line is checked when it runs git or gh, or changes what a command name runs (an alias
# can turn `g push` into `git push`).
_ENVIRONMENT_TRIGGERS = {"git", "gh", "alias", "hash", "enable"}
# A raw word whose part before `=` holds a `$`, a quote, or a backslash: its name is hidden.
_HIDDEN_ASSIGNMENT = re.compile(r"""^[^=\s]*[$"'\\][^=\s]*=""")
# Options that run a program or write a file, on any subcommand. Git accepts any unambiguous
# abbreviation of a long option (`git fetch --upload=x`), so a prefix of one counts too.
_GIT_RISKY_OPTIONS = ("--output", "--upload-pack", "--receive-pack", "--exec", "--ext-diff",
                      "--textconv", "--open-files-in-pager", "--filters")
# Read options whose names are prefixes of a risky one.
_GIT_SAFE_PREFIXES = {"--text", "--filter"}


def _read_only_denial(command, read_file=None):
    """Why a read-only agent may not run `command` (a _Command), or None."""
    words = command.words
    if words[0].startswith("$"):
        return "a dynamic command name"
    if words[0] == "gh":
        return _gh_write(list(words[1:]))
    if words[0] == "git":
        if any(_assignment_word(t) or Path(t).name == "env" for t in command.prefix):
            return "git with an environment override"
        if command.workdir is not None and not _own_checkout(command.workdir, read_file):
            return ("git -C outside this checkout and its worktrees, which runs that "
                    "repository's configured programs")
        return _git_write(list(words[1:]), redirections=True)
    return None


def _own_checkout(workdir, read_file):
    """True when `git -C <workdir>` names this checkout, another worktree of its repository
    as both `.git` files show (#162), or its main checkout (#585). git refuses to track a
    `.git` path, so a pull request cannot plant one; another repository runs its own pager,
    diff drivers, and fsmonitor."""
    if os.path.normpath(workdir) == ".":
        return True
    if read_file is None:
        return False
    text = read_file(".git")
    here = _common_directory(text)
    if here is None:
        return False
    if here == _common_directory(read_file(os.path.join(workdir, ".git"))):
        return True
    return _main_checkout(workdir, _git_pointer(text), read_file) == os.path.normpath(here)


def _git_pointer(text):
    """The directory a worktree's `.git` file (`gitdir: <path>`) points to, or None.

    Only the strict form counts (#1757): exactly `gitdir: `, the path verbatim, then at most
    one `\\n` or `\\r\\n`; whitespace around the path, a control character or a NUL byte names
    no directory, since git reads such a path as another. This is integrity._named's rule on
    text: the policy gets the file's text from the adapter's `read_file`, never a path, and
    does not import the integrity core, so a core that fails to import cannot change what the
    policy decides."""
    return _pointer_line(text, "gitdir: ")


def _pointer_line(text, prefix):
    """The path the text of a one-line git pointer file names after `prefix`, or None: the
    strict form of _git_pointer, for `.git` (`gitdir: `) and `<pointer>/gitdir` (no prefix)."""
    if not text:
        return None
    for ending in ("\r\n", "\n"):
        if text.endswith(ending):
            text = text[:-len(ending)]
            break
    if not text.startswith(prefix):
        return None
    target = text[len(prefix):]
    if not target or target != target.strip() or any(
            ord(char) < 0x20 or ord(char) == 0x7F for char in target):
        return None
    return target


def _common_directory(text):
    """The repository a worktree's `.git` file (`gitdir: <repo>/worktrees/<name>`) points to."""
    head, sep, _ = (_git_pointer(text) or "").rpartition("/worktrees/")
    return head if sep and head else None


def _main_checkout(workdir, pointer, read_file):
    """The `.git` path of the checkout `workdir` names, as an absolute normalized path, or
    None when it cannot be judged without I/O beyond `read_file`. The main checkout's `.git`
    is a directory, so it is judged by its path: equal to the worktree's common directory.

    A relative `workdir` resolves from this worktree's own path, which git records in
    `<pointer>/gitdir`, read in the strict form of _git_pointer (#1757): a loose file gives
    None, never the stripped path. A `..` after a name is refused: the name may be a symlink
    a pull request plants, which the shell follows while the text does not."""
    parts = [part for part in workdir.split("/") if part not in ("", ".")]
    if ".." in parts[next((i for i, part in enumerate(parts) if part != ".."), len(parts)):]:
        return None
    if os.path.isabs(workdir):
        base = "/"
    else:
        recorded = read_file(os.path.join(pointer, "gitdir")) if pointer else None
        base = os.path.dirname(_pointer_line(recorded, "") or "")
        if not os.path.isabs(base):
            return None
    return os.path.normpath(os.path.join(base, *parts, ".git"))


def _environment_change(command):
    """Why `command` (a whole line) changes the shell environment, or None.

    Every simple command on the line counts, inside substitutions and `sh -c` scripts too. The
    words are judged after quote removal, so `export G"IT_DIR"=x` is `export`, and a variable
    name is never needed: any assignment and any builtin in _ENVIRONMENT_BUILTINS is denied.
    """
    raw_segments, substitutions = _split(command)
    for raw in raw_segments:
        reason = _segment_environment_change(raw)
        if reason:
            return reason
    for sub in substitutions:
        reason = _environment_change(sub)
        if reason:
            return reason
    return None


def _segment_environment_change(raw):
    for word in raw.split():
        if _HIDDEN_ASSIGNMENT.match(word):
            return "an assignment to a variable whose name is quoted, escaped, or expanded"
        if not (_assignment_word(word) or word in _KEYWORDS
                or Path(word).name in _WRAPPERS):
            break
    global _unwrap_steps
    tokens = _shell_words(raw)
    i, n = 0, len(tokens)
    while i < n:  # by index: a copy of the words left at each step is quadratic (#360)
        word, name = tokens[i], Path(tokens[i]).name
        if _assignment_word(word):
            variable = word[:_assignment_end(word)].rstrip("+")
            return f"the assignment {variable}, which changes the environment"
        if word in _ENVIRONMENT_BUILTINS or name in _ENVIRONMENT_BUILTINS:
            return f"{name or word}, which changes the environment or runs unseen text"
        if name == "printf" and any(t.startswith("-v") for t in tokens[i + 1:]):
            return "printf -v, which sets a variable"
        start = i
        if word in _KEYWORDS:
            i += 1
        elif name in _WRAPPERS:
            found, _, i = _option_scan(tokens, i + 1, _WRAPPER_OPTIONS.get(name, _NO_OPTIONS))
            if _unknown_option(found):
                return f"{name} {_unknown_option(found)}, an option the policy does not know"
            split = [value for option, value in found
                     if option in ("-S", "--split-string") and value is not None]
            if name == "env" and split:  # its words are read as _unwrap_words reads them
                split = [_env_split(value) for value in split]
                if None in split:
                    return ("env -S, whose string expands variables or is one the policy "
                            "cannot split")
                kept = [part for option, value in found if option not in ("-S", "--split-string")
                        for part in ([option] if value is None else [option, value])]
                tokens = (tokens[:start] + [word] + kept
                          + [w for value in split for w in value] + tokens[i:])
                i, n = start, len(tokens)
                _unwrap_steps += n
                continue
            if name == "env" and i < n and tokens[i] == "-":
                i += 1  # `env -`, which is `env -i`
            if name == "timeout" and i < n:
                if not _DURATION.match(tokens[i]):
                    return f"timeout {tokens[i]}, a duration the policy cannot read"
                i += 1
        else:
            break
        _unwrap_steps += i - start
    _unwrap_steps += n - i
    script = _shell_script(tokens[i:])
    return _environment_change(script) if script is not None else None


def _gh_write(args):
    if "--help" in args or "-h" in args:
        return None
    path, positions = _gh_command(args)
    rest = [a for k, a in enumerate(args) if k not in positions]
    if not path:
        return None if rest == ["--version"] else "gh without a subcommand"
    if path[0] in _GH_TOP_READS:
        return None
    if path[0] == "api":
        if any(_gh_log_endpoint(word) for word in rest):
            return f"gh api on a logs endpoint, {_JOB_LOG_HINT}"
        return _gh_api_write(rest)
    if len(path) < 2:
        return f"gh {path[0]}"
    key = tuple(path)
    if key == ("run", "view") and any(word.startswith("--log") for word in rest):
        return f"gh run view --log, {_JOB_LOG_HINT}"
    if key in _GH_READS:
        return None
    if key == ("pr", "review"):
        return _gh_review_write(rest)
    return f"gh {path[0]} {path[1]}"


def _gh_log_endpoint(word):
    """True when `word` of a `gh api` command may name a logs endpoint of GitHub Actions
    (`repos/<owner>/<repo>/actions/jobs/<id>/logs`, `.../actions/runs/<id>/logs`, a run
    attempt's): a raw, unbounded log a read-only agent reads through the helper instead
    (#1714). The word is read without regard to case, percent-encoding, a query or fragment,
    a leading host, and empty or `.` segments: it counts when its last segment is `logs` and
    a segment `actions` is followed by `jobs` or `runs`. So does a word with an `actions`
    segment that holds a glob or brace the shell may expand into such a path (the words are
    read after quote removal, so a quoted one counts too): `*`, `[`, a `{` other than gh's
    `{owner}`, `{repo}`, and `{branch}`, or a `?` that starts no `name=value` query."""
    text = re.sub(r"%([0-9A-Fa-f]{2})", lambda match: chr(int(match.group(1), 16)), word)
    path, mark, query = text.lower().partition("?")
    path = path.partition("#")[0]
    segments = [part for part in path.split("/") if part not in ("", ".")]
    if "actions" not in segments:
        return False
    plain = path
    for placeholder in ("{owner}", "{repo}", "{branch}"):
        plain = plain.replace(placeholder, "")
    if any(ch in plain for ch in "*[{") or (
            mark and not re.match(r"[a-z0-9_.\[\]-]+=", query)):
        return True
    return segments[-1] == "logs" and any(
        here == "actions" and after in ("jobs", "runs")
        for here, after in zip(segments, segments[1:]))


def _gh_review_write(rest):
    """Why `gh pr review <rest>` is not a plain comment, or None. Options are read as gh reads
    them: `-b`, `-F`, and `-R` take the rest of their group or the next word as a value."""
    verdict = comment = False
    i = 0
    while i < len(rest):
        word = rest[i]
        i += 1
        if word == "--":
            break
        if word.startswith("--"):
            name, eq, _ = word.partition("=")
            verdict |= name in ("--approve", "--request-changes")
            comment |= name == "--comment"
            if name in ("--body", "--body-file", "--repo") and not eq:
                i += 1
        elif word.startswith("-") and len(word) > 1:
            for k, letter in enumerate(word[1:], 1):
                verdict |= letter in "ar"
                comment |= letter == "c"
                if letter in "bFR":
                    i += 0 if word[k + 1:] else 1
                    break
    if verdict:
        return "gh pr review with a verdict"
    return None if comment else "gh pr review without --comment"


def _gh_api_write(args):
    i = 0
    while i < len(args):
        word = args[i]
        i += 1
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            if name == "--method":
                if not eq:
                    value = args[i] if i < len(args) else ""
                    i += 1
                if value.upper() != "GET":
                    return f"gh api --method {value or '(none)'}"
            elif name in _GH_API_VALUE_OPTIONS:
                i += 0 if eq else 1
            elif name not in _GH_API_FLAGS:
                return f"gh api {name}"
        elif word.startswith("-") and len(word) > 1:
            for k, letter in enumerate(word[1:], 1):
                if letter in "fF":
                    return "gh api with request fields"
                if letter in _GH_API_VALUE_LETTERS:
                    value = word[k + 1:]
                    if not value:
                        value = args[i] if i < len(args) else ""
                        i += 1
                    if letter == "X" and value.upper() != "GET":
                        return f"gh api -X {value or '(none)'}"
                    break
    return None


def _git_write(args, redirections=False):
    # `redirections` is True when `args` still hold the line's redirection words
    # (_git_merge_tree_read). Global options first: only `-C <dir>` and flags that change no configuration pass, so a
    # later `--help` cannot hide a `-c` before it. An option that prints and exits is judged
    # with the subcommand after it, as the gates judge it, so it never makes a gated command
    # less strict than the command alone (#990).
    i, prints = 0, False
    while i < len(args) and args[i].startswith("-"):
        word = args[i]
        if word == "-C":
            i += 2
        elif word in _GIT_GLOBAL_FLAGS:
            i += 1
        elif word in _GIT_PRINT_OPTIONS:
            i, prints = i + 1, True
        else:
            return f"git {word.partition('=')[0]}, a configuration override"
    if i >= len(args):
        return None if prints else "git without a subcommand"
    sub, rest = args[i], args[i + 1:]
    # `git <sub> --help` runs `git help <sub>`; a lone `-h` prints the usage. Elsewhere `-h` can
    # be an ordinary option (`git grep -h`, `git ls-remote -h`), so it is checked like any other.
    if rest[:1] == ["--help"] or rest == ["-h"]:
        return None
    if any(_git_risky_option(a) for a in rest) or (sub == "grep" and _git_grep_pager(rest)):
        return f"git {sub} with an option that runs a program or writes a file"
    if sub == "archive" and _git_archive_output(rest):
        return "git archive -o, which writes a file (the archive goes to stdout only)"
    if sub in _GIT_READS or sub == "archive":
        return None
    if sub == "switch" and ("--detach" in rest or "-d" in rest):
        return None
    if sub in _GIT_READ_FORMS and (rest[0] if rest else None) in _GIT_READ_FORMS[sub]:
        return None
    if sub == "remote" and _git_remote_read(rest):
        return None
    if sub == "notes" and _git_notes_read(rest):
        return None
    if sub == "reflog" and (rest[0] if rest else None) not in _GIT_REFLOG_WRITES:
        return None
    if sub == "config" and _git_config_read(rest):
        return None
    if sub == "tag" and _git_tag_read(rest):
        return None
    if sub == "merge-tree" and _git_merge_tree_read(rest, redirections):
        return None
    return f"git {sub}"


def _git_revision(word):
    """True when `word` names a revision as _GIT_REVISION reads one."""
    return bool(_GIT_REVISION.match(word)) and ".." not in word and "//" not in word


def _git_merge_tree_read(args, redirections=False):
    """True when `git merge-tree <args>` is `--write-tree` with exactly two revisions (#1240,
    template ADR 0016 amendment of 2026-12-12): git merges them in memory, stores the result
    as objects no ref names, and prints it; it writes no ref, index, or working tree. Every
    word is on the list or the form is denied: `--stdin` and `-z` read merges the policy
    cannot see, `-X` changes how git merges, and the trivial-merge mode, an abbreviation, a
    `--`, and an unknown option are forms the policy does not read.

    `redirections` is True for the words of the line's first parse, which keeps each
    redirection among them (`2>&1`, `>` and its target): they are skipped here, and the
    allowlist judges them (_redirection_denial) and reads the words again without them, where
    a quoted `>` is a word like any other and is refused."""
    revisions, skip = [], False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg in _GIT_MERGE_TREE_FLAGS:
            continue
        redirection = _LEADING_REDIRECTION.match(arg) if redirections else None
        if redirection:
            skip = redirection.end() == len(arg)  # the operator alone: its target follows
            continue
        name, equals, value = arg.partition("=")
        if name == "--merge-base" and equals:
            if not _git_revision(value):
                return False
        elif _git_revision(arg):
            revisions.append(arg)
        else:
            return False
    return "--write-tree" in args and len(revisions) == 2


def _git_tag_list(words):
    """True when the simple command `words` (global options kept) is a `git tag` that git runs
    in list mode, by the same parse as the read-only allowlist (_git_tag_read)."""
    if not words or Path(words[0]).name != "git":
        return False
    words, _ = _strip_globals(["git"] + list(words[1:]))
    return words[1:2] == ["tag"] and _git_tag_read(words[2:])


# `git merge` options that change neither what is merged nor how: output only.
_FAST_FORWARD_QUIET = {"-q", "--quiet"}
# The current branch's own upstream. A branch's configured upstream ref (`origin/feat/x`)
# would need the current branch and its config, which the policy does not read.
_OWN_UPSTREAM = {"@{u}", "@{upstream}"}


# Characters by which bash makes one typed word into another word or several: parameter and
# command substitution, globs, and braces.
_SHELL_EXPANDING = frozenset("$`*?[]{}")


def _raw_words(raw):
    """The words of the simple command text `raw` as typed, quotes kept, or None when they
    cannot be read."""
    lexer = shlex.shlex(raw, posix=False)
    lexer.whitespace_split, lexer.commenters = True, ""
    try:
        return list(lexer)
    except ValueError:
        return None


def _upstream_fast_forward(c):
    """True when the simple command `c` is exactly `git [-C <dir>] merge --ff-only [-q |
    --quiet] [@{u} | @{upstream}]` (#585): a fast-forward onto the current branch's own
    upstream, which git also reads for no commit (`merge.defaultToUpstream`). It moves the
    branch to a commit already on its remote and creates no merge.

    The rule is an allowlist of the typed words: no prefix (an assignment, `env`, `xargs`,
    `sudo`, `command`, or any other runner can redefine the upstream or append a branch), the
    program typed as `git`, a `<dir>` with no expansion, glob, or brace (an unquoted `$X` can
    split into `-c branch.<name>.merge=...`), and every other word typed as is. Anything else
    stays a local merge."""
    words = list(c.words)
    raw = _raw_words(c.raw)
    if c.prefix or raw is None or len(raw) != len(words) or raw[0] != "git":
        return False
    for typed, word in zip(raw, words):
        try:
            if shlex.split(typed) != [word]:
                return False
        except ValueError:
            return False
    i = 1
    if words[1:2] == ["-C"]:
        if len(words) < 3 or _SHELL_EXPANDING & set(raw[2]):
            return False
        i = 3
    if raw[i:] != words[i:] or words[i:i + 2] != ["merge", "--ff-only"]:
        return False
    rest = words[i + 2:]
    if rest[:1] and rest[0] in _FAST_FORWARD_QUIET:
        rest = rest[1:]
    return len(rest) <= 1 and all(word in _OWN_UPSTREAM for word in rest)


# What lets a line's words hold `merge` (#1475): the word in its text (_gate_text), or a word
# the shell builds (an expansion, a substitution, a brace).
_MERGE_TEXT = re.compile(r"merge|[$`{]", re.IGNORECASE)


def _may_hide_merge(line):
    """False when no command of `line` can trip _hidden_merge, so the line need not be read
    again for it (#1475): it needs a typed word holding `merge`, and only the text of the line
    (_gate_text) or a word the shell builds from it gives a word one."""
    return bool(_MERGE_TEXT.search(_gate_text(line)))


def _hidden_merge(c):
    """True when the git command `c` can run `git merge` through a word the shell builds where
    git reads its subcommand: `git $X merge`, `git ${X}merge`, or a global option value that
    splits into more words (`git -C {a,b} merge`). The local-merge rule reads the normalized
    text, where such a word stands as the subcommand, so it does not see the merge. A line
    _may_hide_merge clears is not read for it."""
    if not c.words or c.words[0] != "git":
        return False
    raw = _raw_words(c.raw) or []
    start = next((k for k, typed in enumerate(raw)
                  if typed.lstrip("\\").rpartition("/")[2] == "git"), len(raw))
    split, i = False, start + 1
    while i < len(raw):
        typed = raw[i]
        if _SHELL_EXPANDING & set(typed):
            return any(word.strip("'\"").endswith("merge") for word in raw[i:])
        if typed in ("-C", "-c") and i + 1 < len(raw):
            split |= bool(_SHELL_EXPANDING & set(raw[i + 1]))
            i += 2
        elif typed.startswith("-"):
            i += 1
        else:
            return split and typed == "merge"
    return False


# Words a runner adds to a git command at run time (#597): `xargs` appends the words it reads,
# or puts them where its replacement string stands, and `find -exec` and GNU parallel put a
# value where `{}` stands. The policy cannot see them, so it judges the command as if each
# could be any word: _run_time_variants writes in each word below that trips a shared gate (a
# branch for the merge, tag, and dev/main push rules; a directory for the staging rule; a
# release tag name, or its number after a typed `v` (`xargs -I N git push origin vN`), for the
# tag push rule; a delete option for the remote delete rule), and a branch under each bot
# prefix for the bot-branch rule.
_RUN_TIME_WORDS = ("main", ".", "v1", "1", "--delete")
# What `find -exec`, GNU parallel, and `xargs -i` or `--replace` without a value replace.
_RUN_TIME_PLACEHOLDER = "{}"
_XARGS_REPLACE_OPTIONS = ("-I", "-i", "--replace")
# The runners of _COMMAND_RUNNERS that put a value where `{}` stands in the command they run.
_PLACEHOLDER_RUNNERS = ("find", "parallel")


def _runner_slots(prefix, runner):
    """The run-time slots (see _run_time_slots) of the commands that the runner `runner`, run
    after the wrapper words `prefix`, runs: an `xargs` among those words adds its words to the
    runner's, and so to the commands it runs, through any chain of runners (`xargs watch -x
    git merge`, review of #627); `find -exec` and `parallel` fill in `{}`."""
    appends, placeholders = _run_time_slots(prefix)
    if runner in _PLACEHOLDER_RUNNERS:
        placeholders = placeholders | {_RUN_TIME_PLACEHOLDER}
    return appends, placeholders


def _run_time_slots(prefix):
    """(appends, placeholders) for a command run after the wrapper words `prefix`: whether an
    `xargs` among them appends words to it (one without a replacement string), and the strings
    replaced in its words at run time (the replacement string of each `xargs -I`, `-i`, or
    `--replace`). `{}` is one only where a runner fills it in (_runner_slots): typed directly,
    it is a word."""
    appends, placeholders = False, frozenset()
    for k, word in enumerate(prefix):
        if Path(word).name != "xargs":
            continue
        found, _ = _options(list(prefix[k + 1:]), _WRAPPER_OPTIONS["xargs"])
        replace = [value or _RUN_TIME_PLACEHOLDER for option, value in found
                   if option in _XARGS_REPLACE_OPTIONS]
        if replace:
            placeholders = placeholders | frozenset(replace)
        else:
            appends = True
    return appends, placeholders


def _run_time_variants(commands, config):
    """A _Command for each git command among `commands` that gets words at run time
    (the run-time slots of its own prefix words and of the runners that run it, see _Fed) and
    each of the run time words: the word appended, or in place of each
    placeholder its words hold. The rules and the push checks judge these beside the command
    itself, so a gate that one of them trips takes its action (#597). Each keeps the command's
    runner words, so the upstream fast-forward exemption never applies to it."""
    values = _RUN_TIME_WORDS + tuple(prefix + "x" for prefix in bot_branch_prefixes(config))
    found = []
    for c in commands:
        if not c.words or c.words[0] != "git":
            continue
        words = list(c.words)
        appends, placeholders = _merged_slots(_run_time_slots(c.prefix), c.fed)
        marked = [p for p in placeholders if any(p in word for word in words[1:])]
        for value in values if appends or marked else ():
            filled = [words + [value]] if appends else []
            filled += [words[:1] + [word.replace(p, value) for word in words[1:]]
                       for p in marked]
            for new in filled:
                stripped, workdir = _strip_globals(new)
                found.append(_Command(tuple(new), _joined(stripped), workdir, c.prefix, c.raw,
                                      assignments=c.assignments))
    return found


def _git_tag_read(rest):
    """True when `git tag <rest>` lists tags: every option is a list option, and git is in list
    mode (no other word, or a list option), so no word is a tag name to create. `-d`, `-a`,
    `-s`, `-u`, `-f`, `-m`, `-F`, `-e`, any other option, and abbreviations are refused."""
    listing, words, i = False, [], 0
    while i < len(rest):
        arg = rest[i]
        i += 1
        if arg == "--":
            words.extend(rest[i:])
            break
        name, eq, _ = arg.partition("=")
        if _GIT_TAG_COUNT.match(arg):
            listing = True
        elif name in _GIT_TAG_LIST_OPTIONS or name in _GIT_TAG_VALUE_OPTIONS:
            listing |= name in _GIT_TAG_LIST_OPTIONS
            if name in _GIT_TAG_VALUE_OPTIONS and not eq and i < len(rest):
                i += 1
            elif eq and name not in _GIT_TAG_VALUE_OPTIONS:
                return False
        elif arg.startswith("-") and arg != "-":
            return False
        else:
            words.append(arg)
    return listing or not words


def _git_remote_read(rest):
    """True for `git remote [-v] [show | get-url ...]`: its options come before the verb."""
    while rest and rest[0] in ("-v", "--verbose"):
        rest = rest[1:]
    return (rest[0] if rest else None) in _GIT_REMOTE_READS


def _git_notes_read(rest):
    """True for `git notes [--ref <ref>] [list | show ...]`."""
    if rest[:1] == ["--ref"]:
        rest = rest[2:]
    elif rest and rest[0].startswith("--ref="):
        rest = rest[1:]
    return (rest[0] if rest else None) in _GIT_NOTES_READS


def _git_config_read(rest):
    """True when every option of `git config` is a read option, with a read action."""
    if rest[:1] in (["get"], ["list"]):
        flags, action = _GIT_CONFIG_FLAGS | _GIT_CONFIG_SUBCOMMAND_FLAGS, True
        rest = rest[1:]
    else:
        flags, action = _GIT_CONFIG_FLAGS | _GIT_CONFIG_ACTIONS, False
    for arg in rest:
        if not arg.startswith("-"):
            continue
        if arg not in flags and not arg.startswith("--type="):
            return False
        action = action or arg in _GIT_CONFIG_ACTIONS
    return action


def _git_risky_option(arg):
    """True when `arg` is a risky long option or an abbreviation of one."""
    name = arg.partition("=")[0]
    if not name.startswith("--") or len(name) < 3 or name in _GIT_SAFE_PREFIXES:
        return False
    return any(risky.startswith(name) for risky in _GIT_RISKY_OPTIONS)


def _git_grep_pager(rest):
    """True when `git grep` gets -O (open the matches in a pager, which runs a program)."""
    for arg in rest:
        if arg == "--":
            return False
        if arg.startswith("-") and not arg.startswith("--") and "O" in arg:
            return True
    return False


def _git_archive_output(rest):
    """True when `git archive` gets -o (alone or in a group, such as `-vo`), before `--`.

    `--output` and its abbreviations are risky options on every subcommand. Any path can name
    the worktree (`/proc/self/cwd/x`, a symlink), so the archive goes to stdout only.
    """
    for arg in rest:
        if arg == "--":
            return False
        if arg.startswith("-") and not arg.startswith("--") and "o" in arg:
            return True
    return False


# ---- Read-only agents: the allowlist (template ADR 0016) ------------------------------------
# On every line, a read-only agent may run only a sequence of simple commands joined by `&&`,
# `||`, `;`, a newline, or `|`, each of whose command word is a plain literal from the lists
# below: no expansion, substitution, glob, brace, or quote in it (#148, round 1 of #166). The
# checks above judge what each git and gh command does; this one judges every other command and
# the shell around them, by what it allows instead of what it recognises, so a git spelled
# `/usr/bin/gi[t]` or `$(printf ...)` is denied without being recognised. The configured gate
# commands (_GATE_KEYS) are allowed as whole lines, exactly as configured or followed by one
# trimming pipe, and so are the lines a `review_commands` entry names (#231).
#
# Commands that only read and print, and take no option that writes a file or runs a program:
# their arguments may hold expansions, and a command substitution whose own line passes.
# `stat`, `sha256sum`, `od`, `id`, and `ps` joined them so no project has to list them in
# `review_commands` (#579); `sed`, `awk`, interpreters, and loops stay out, since they can
# write or run code.
_PLAIN_READERS = {"cat", "grep", "head", "wc", "cut", "tr", "diff", "cmp", "comm", "ls",
                  "echo", "pwd", "true", "false", "test", "[", "jq", "stat", "sha256sum",
                  "od", "id", "ps"}
# What a read-only agent's denial for a command word off the allowlist adds (#579).
_REVIEW_COMMANDS_HINT = (
    "; a project allows another vetted read command by adding it to review_commands in "
    ".agents/config.json")
# Commands whose arguments are checked one by one, so each argument must be literal: no
# expansion or substitution (its output could add an option such as `--upload-pack=x`), and no
# glob at the start of a word (a file named `--output=x` in the worktree would become one).
# `tail` is one (#231): an argument such as `$(printf %s -f)` would make it follow a file.
_CHECKED_COMMANDS = {"git", "gh", "sort", "uniq", "find", "printf", "cd", "mktemp", "rm",
                     "mkdir", "python3", "man", "tail", "scripts/sync-claude-skills.sh"}
# The shell keyword `time` as _lex reads the bare word: literal, unquoted, nothing expanded. A
# read-only agent may put it before a command, which is then judged as if it were absent
# (#1240, template ADR 0016 amendment of 2026-12-12).
_TIME_KEYWORD = ("time", False, "time", False)
# The keyword at the start of a line, before a whole-line form (a gate, a `review_commands`
# entry, a review script).
_TIMED_LINE = re.compile(r"[ \t]*time[ \t]+(?=[^ \t])")
# `PYTHONPATH=. python3 -m unittest` as _lex reads its first four words, each literal and
# unquoted: the one form in which a read-only agent may set PYTHONPATH (#1240). Any other
# value (`.:/tmp`, `"."`), assignment, or program after it is not this prefix.
_UNITTEST_PATH_PREFIX = tuple(
    (word, False, word, False) for word in ("PYTHONPATH=.", "python3", "-m", "unittest"))
# `TEST_TIER=slow` as _lex reads it, literal and unquoted: the one assignment a read-only
# agent may put first on a test line (#1668, template ADR 0016 amendment of 2026-12-24), before
# `python3 -m unittest`, `PYTHONPATH=. python3 -m unittest`, or the runner's whole line
# (_SLOW_TIER_LINE), so the slow tier (#1617) runs. No other value, name, or position.
_SLOW_TIER_PREFIX = ("TEST_TIER=slow", False, "TEST_TIER=slow", False)
_UNITTEST_WORDS = _UNITTEST_PATH_PREFIX[1:]
_SLOW_TIER_LINE = re.compile(r"[ \t]*TEST_TIER=slow[ \t]+(?=[^ \t])")
# The commands in .agents/config.json a reviewer runs as its gates, each allowed as a whole line.
_GATE_KEYS = ("lint_command", "test_command", "coverage_command")
# The integration gate is cited from CI or left to the maintainer: it is a gate for a
# read-only agent only when a `review_commands` entry is that same line (#1770, template ADR
# 0016 amendment of 2026-12-26).
_INTEGRATION_GATE_KEY = "integration_test_command"
# What may follow a gate command on its line (#231): `2>&1` at most, then one pipe into
# `tail` or `head` with a literal line count (`-n N`, `-nN`, or `-N`), and nothing after it.
_TRIMMING_PIPE = re.compile(r"(?:[ \t]+2>&1)?[ \t]*\|[ \t]*(?:tail|head)[ \t]+"
                            r"(?:-n[ \t]*|-)[0-9]+\Z")
# Characters a `review_commands` line or entry never holds, quoted or not (#231): redirection,
# operators, substitution and expansion, subshells, comments, and line breaks.
_REVIEW_REFUSED = set("<>|;&`$()#\n\r")
# An assignment a `review_commands` entry may start with (#422, template ADR 0034): a literal
# name, `=`, and a value of plain characters only, so nothing in it expands: no `$`, quote,
# backslash, glob, brace, or `~` (bash expands `~` after `=` and `:` in an assignment).
_LITERAL_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=([A-Za-z0-9_@%+=:,./-]*)\Z")
# The variables no `review_commands` assignment sets (template ADR 0034), compared in upper
# case, so `pythonpath` and `Ld_Preload` count too (bash names are case-sensitive, but a
# case-insensitive environment such as Windows' reads `Path` as PATH): each changes where a
# program finds programs, libraries, modules, or configuration, loads or runs code, or changes
# how the shell or an interpreter reads its input. The prefixes cover a family each.
_REFUSED_ASSIGNMENT_NAMES = frozenset({
    "PATH", "HOME", "ENV", "IFS", "CDPATH", "TMPDIR", "SHELL", "SHELLOPTS", "PS4",
    "PROMPT_COMMAND", "POSIXLY_CORRECT", "GOFLAGS", "GOENV", "GOTOOLCHAIN", "JAVA_TOOL_OPTIONS",
    "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH", "MANOPT", "MANPATH", "MANROFFOPT", "LESS",
    "GREP_OPTIONS", "GCONV_PATH", "LOCPATH", "NLSPATH", "GLIBC_TUNABLES",
}) | _COMMAND_VARIABLES | _UNREAD_VARIABLES | _PARALLEL_VARIABLES
_REFUSED_ASSIGNMENT_PREFIXES = ("PYTHON", "LD_", "DYLD_", "GIT_", "GH_", "SSH_", "BASH", "XDG_",
                                "NODE_", "NPM_CONFIG_", "PERL", "RUBY", "LUA_", "COVERAGE_",
                                "GROFF_")
# The proxy variables (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`, `FTP_PROXY`, ...)
# route a program's network traffic, gh's token-bearing requests among them.
_REFUSED_ASSIGNMENT_SUFFIXES = ("_PROXY",)
# The wait for a PR's checks a read-only agent may run, as a whole line (_check_wait, #299).
_CHECK_WAIT_SCRIPT = "scripts/pr_wait.py"
_CHECK_WAIT_OPTIONS = {"--timeout", "--interval"}
# The bounds scripts/pr_wait.py enforces (its MAX_TIMEOUT and MIN_INTERVAL): --timeout from 1
# to _CHECK_WAIT_MAX_TIMEOUT seconds, --interval at least _CHECK_WAIT_MIN_INTERVAL. The policy
# keeps its own copy and never imports or reads the script at judgement time, since the file
# comes from the checkout under review; ReviewerCheckWaitTest pins both copies equal, so a
# change to one without the other fails CI (#328).
_CHECK_WAIT_MAX_TIMEOUT = 570
_CHECK_WAIT_MIN_INTERVAL = 10
# The release notes printer a read-only agent may run, as a whole line (_release_notes, #446):
# `python3 scripts/release_notes.py <version> [--ref <commit-ish>] [--repo <owner/name>]
# [--unreleased | --title [--description <text>]]`. The
# version and repository shapes copy the script's _VERSION and _REPOSITORY, matched as ASCII;
# ReviewerReleaseNotesTest pins the copies equal. A ref is a commit-ish of plain characters
# that starts with a letter or digit, so it is never an option to the `git rev-parse` and
# `git show` the script runs, and holds no glob, brace, `:`, `@`, quote, or expansion. With
# `--title` (#465, template ADR 0039) the script prints a Release title instead; its
# `--description <text>` value is the one word that may be quoted, since a description has
# spaces, and it must not start with `-`. `--milestone` and `--config` stay out: a milestone
# title holds parentheses, which every reviewer line refuses, and a config path names a file.
# `--unreleased` (#457) checks the summary of the `[Unreleased]` section of a changelog PR.
_RELEASE_NOTES_SCRIPT = "scripts/release_notes.py"
_RELEASE_NOTES_USAGE = ("python3 scripts/release_notes.py <version> [--ref <commit-ish>] "
                        "[--repo <owner/name>] [--unreleased | --title [--description "
                        "<text>]]")
_RELEASE_NOTES_VERSION = re.compile(
    r"v?(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?", re.ASCII)
_RELEASE_NOTES_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", re.ASCII)
_RELEASE_NOTES_OPTIONS = {
    "--ref": re.compile(r"[A-Za-z0-9][A-Za-z0-9._/~^-]*", re.ASCII),
    "--repo": _RELEASE_NOTES_REPOSITORY,
}
_RELEASE_NOTES_FLAGS = {"--title", "--unreleased"}
_RELEASE_NOTES_TEXT_OPTIONS = {"--description"}
# An unquoted `--description` value is a plain literal the shell leaves alone: the characters
# of _LITERAL_ASSIGNMENT's value, not starting with `-` or `~` (tilde expansion).
_RELEASE_NOTES_LITERAL_TEXT = re.compile(r"[A-Za-z0-9_@%+=:,./][A-Za-z0-9_@%+=:,./-]*", re.ASCII)
# The parallel test runner a read-only agent may run, as a whole line (_run_tests, #1641,
# template ADR 0016 amendment of 2026-12-24): `python3 scripts/run_tests.py -s <dir>` with
# the runner's options that write nothing, each option and its value as separate words.
# `--durations` stays out, since it rewrites the file it names. The test directory is a
# relative literal path with no `..` component; a `--pattern` or `--exclude` value is never
# empty, never starts with `-`, and holds a glob character only quoted (_review_words).
# `--quiet` is a flag with no value, accepted once in any position (#1856): it changes what
# the runner prints, and the failure log it writes is a file the runner names itself in the
# system temporary directory, never a path on the line.
_RUN_TESTS_SCRIPT = "scripts/run_tests.py"
_RUN_TESTS_FLAGS = ("--quiet",)
_RUN_TESTS_DIRECTORY = ("-s", "--start-directory")
_RUN_TESTS_NUMBERS = ("-j", "--jobs", "--timeout")
_RUN_TESTS_PATTERNS = ("--pattern", "--exclude")
_RUN_TESTS_PATH = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_./-]*", re.ASCII)
_RUN_TESTS_PATTERN = re.compile(r"[A-Za-z0-9_.*?\[\]!][A-Za-z0-9_.*?\[\]!-]*", re.ASCII)
# The bounded reader of one CI job's log a read-only agent may run, as a whole line (_job_log,
# #1714, template ADR 0016 amendment of 2026-12-26): `python3 scripts/job_log.py <job id>
# [--grep TEXT] [--tail N | --head N]`. The id and count shapes copy the script's JOB_ID and
# COUNT, and ReviewerJobLogTest pins the copies and the option names equal: as for the wait,
# the policy never reads the script when it judges a line.
_JOB_LOG_SCRIPT = "scripts/job_log.py"
_JOB_LOG_ID = re.compile(r"[0-9]{1,20}")
_JOB_LOG_COUNT = re.compile(r"[0-9]{1,9}")
_JOB_LOG_COUNTS = frozenset({"--tail", "--head"})
_JOB_LOG_TEXTS = frozenset({"--grep"})
# What a read-only agent's denial of a raw log read names (_gh_raw_log).
_JOB_LOG_HINT = (f"a raw job log, which is unbounded untrusted text: read one with python3 "
                 f"{_JOB_LOG_SCRIPT} <job id>, bounded and without its escape sequences "
                 f"(#1714)")
# The directory a `review_commands` entry may name a script in, `python3 scripts/<name>.py`
# (_review_script, template ADR 0021).
_REVIEW_SCRIPT_DIRECTORY = "scripts/"
# The template scripts that write to git, GitHub, or files outside a temporary directory. No
# `review_commands` entry naming one allows a line, matched by file name in any word of the
# entry and compared without regard to case (a case-insensitive filesystem runs
# `Agent_Merge.py`), so no spelling of the path (`./scripts/x.py`, `scripts//x.py`) and no
# `-m scripts.<name>` escapes it (_writing_script, #330, template ADR 0023). The allowlist
# judges sync-claude-skills.sh itself and keeps allowing its `--check` line.
_WRITING_SCRIPTS = frozenset({
    "agent_merge.py",          # merges a PR, comments on it, appends to its log
    "rebase_ticket.py",        # rebases a ticket branch and force-pushes it
    "agents_clean.py",         # removes worktrees and deletes branches
    "sprint_sync.py",          # resets the local sprint branch to its tip on origin
    "sprint_issues.py",        # creates issues, links sub-issues, sets milestones
    "agent_threads.py",        # posts replies to review threads
    "project_sync.py",         # --apply edits the board and closes issues and milestones
    "project_board.py",        # --apply edits board fields and views
    "review_base.py",          # adds a worktree and runs commands in it (template ADR 0026)
    "install.sh",              # writes the template into a repository
    "sync-claude-skills.sh",   # rewrites .claude/skills without --check
})
# `python3 -m <module>`: the modules the allowlist judges itself.
_PYTHON_MODULES = {"json.tool", "unittest"}
# man options that only choose what to print (#231); `-P`/`--pager` must name `cat`, and
# `-s`/`-S` take a section list. Every other option is denied: `-H`/`--html` runs a browser,
# `-T`, `-t`, `-X`, `-Z` format for other devices or viewers, `-l` formats a file, `-C`
# reads another configuration, `-p` picks preprocessors.
_MAN_FLAGS = {"-a", "--all", "-f", "--whatis", "-k", "--apropos", "-w", "--where", "--path"}
_MAN_SECTION_OPTIONS = {"-s", "-S"}
# python3 -m json.tool options that only change how the one input prints (#231).
_JSON_TOOL_FLAGS = {"--sort-keys", "--compact", "--json-lines", "--no-ensure-ascii", "--tab",
                    "--no-indent"}
# Characters that make a command word a pattern (`[` alone is the test command).
_PATTERN_CHARACTERS = "*?[]{}"
# find primaries that run a program or write or delete a file (`-fprint`, `-fprint0`, and
# `-fprintf` are matched by prefix).
_FIND_ACTIONS = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fls"}
# sort options that write a file or run a program (an abbreviation counts), and its option
# table (GNU coreutils 9.4 sort.c, for _read_options): the short options that take a value,
# and the long ones with and without a value (`--check` takes one only after `=`). `-y` is
# not a value option: sort ignores its next word only when that is all digits (#422).
_SORT_RISKY = ("--output", "--compress-program", "--temporary-directory")
_SORT_VALUE_LETTERS = "koStT"
_SORT_VALUE_LONGS = frozenset({
    "--batch-size", "--buffer-size", "--compress-program", "--field-separator", "--files0-from",
    "--key", "--output", "--parallel", "--random-source", "--sort", "--temporary-directory"})
_SORT_FLAG_LONGS = frozenset({
    "--check", "--debug", "--dictionary-order", "--general-numeric-sort", "--help",
    "--human-numeric-sort", "--ignore-case", "--ignore-leading-blanks", "--ignore-nonprinting",
    "--merge", "--month-sort", "--numeric-sort", "--random-sort", "--reverse", "--stable",
    "--unique", "--version", "--version-sort", "--zero-terminated"})
# uniq options that take the next word as a value; its second operand is a file it writes.
_UNIQ_VALUE_OPTIONS = {"-f", "-s", "-w", "--skip-fields", "--skip-chars", "--check-chars"}
_RM_FLAGS = {"-f", "-r", "-R", "-rf", "-fr", "-Rf", "-fR", "-v", "--force", "--recursive",
             "--verbose"}
_MKDIR_FLAGS = {"-p", "-v", "--parents", "--verbose"}
# mktemp options that write nothing elsewhere (`-p <dir>` and `--tmpdir=<dir>` are checked).
_MKTEMP_FLAGS = {"-d", "-q", "-u", "--directory", "--quiet", "--dry-run"}
_MKTEMP_FLAG_GROUP = re.compile(r"-[dqu]+\Z")
# Where a read-only agent may write: below the system's temporary directories, through no
# `..` and no `.git` component, and three devices. A `python3` script runs only from there.
_TEMPORARY_DIRECTORIES = ("/tmp/", "/var/tmp/", "/private/tmp/", "/var/folders/",
                          "/private/var/folders/")
_OUTPUT_DEVICES = {"/dev/null", "/dev/stdout", "/dev/stderr"}
# Redirection operators, longest first. _plain_line writes each as a word of its own, so the
# word after it is its target.
_REDIRECTIONS = ("<<<", "&>>", ">>", ">|", ">&", "<&", "<>", "&>", ">", "<")
# `${NAME}`, `${1}`, `${@}`: a parameter expansion without an operator, which assigns nothing.
_PLAIN_PARAMETER = re.compile(r"\$\{(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[@*#?$!-])\}")
_GLOB_START = ("*", "?", "[")


def _configured_gate(command, config):
    """True when the line `command` is one of the configured gate commands (_GATE_KEYS),
    exactly, alone or followed by one output-trimming pipe (_TRIMMING_PIPE, #231). A value that
    is empty or still a `{{PLACEHOLDER}}` names no command. The integration gate counts only
    when `review_commands` lists the same line (_integration_gate, #1770)."""
    return any(_gate_run(command, gate) for gate in _gate_lines(config))


def _gate_lines(config):
    """The gate commands a read-only agent runs as whole lines: the values of _GATE_KEYS that
    name a command, and the integration gate when `review_commands` lists the same line."""
    gates = [_gate_line(config.get(key)) for key in _GATE_KEYS]
    integration = _gate_line(config.get(_INTEGRATION_GATE_KEY))
    entries = config.get("review_commands")
    if integration and isinstance(entries, list) and any(
            isinstance(entry, str) and entry.strip() == integration for entry in entries):
        gates.append(integration)
    return [gate for gate in gates if gate]


def _whole_line(line, config, is_script):
    """True when `line` is one of the whole-line forms a read-only agent may run: a
    configured gate, a `review_commands` entry's line, the wait, the release notes printer,
    the test runner, or the job-log reader."""
    return bool(_configured_gate(line, config)
                or _review_command(line, config, is_script)
                or _check_wait(line) or _release_notes(line) or _run_tests(line)
                or _job_log(line) or _review_script(line, config, is_script))


# What may end a gate command on a denied line, for _plain_line_note: an operator, a line
# break, or a redirection with its file descriptor.
_GATE_END = re.compile(r"[ \t]*(?:[;|&\n\r]|[0-9]*[<>])")
# The longest plain line a deny reason quotes.
_PLAIN_LINE_MAX = 200


def _plain_line_note(line, config, is_script):
    """The sentence a read-only agent's allowlist denial adds when the first command of the
    denied `line` passes on a line of its own, or None (#1635, #1739): a configured gate
    followed by an operator or a redirection, named with the one trimming pipe a gate takes
    (_TRIMMING_PIPE), or the text before the line's first unquoted operator or redirection
    when it is a whole-line form (_whole_line), such as a `review_commands` entry's line or
    the test runner's. The sentence is for the report and the next session: it names no
    stated form, and the denied line is not re-run in the session the deny stopped."""
    text = line.strip()
    gate = next((gate for gate in _gate_lines(config)
                 if text.startswith(gate) and _GATE_END.match(text, len(gate))), None)
    plain = gate or _first_command(text)
    if not plain or len(plain) > _PLAIN_LINE_MAX or "`" in plain or (
            not gate and not _whole_line(plain, config, is_script)):
        return None
    pipe = (", alone or followed by one trimming pipe (`| tail -n <N>` or `| head -n <N>`, "
            "after `2>&1` at most)") if gate else ""
    return (f" What passes is `{plain}` as a line of its own{pipe}: name it in the report of "
            f"this deny, for the next session to run (#1635).")


def _first_command(line):
    """The text of `line` before its first operator or redirection outside quotes, without
    the file descriptor of that redirection, or None when the line holds none, leaves a quote
    open, or starts with one."""
    quote, i = None, 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"':
                i += 1
        elif ch in "'\"":
            quote = ch
        elif ch == "\\":
            i += 1
        elif ch in ";|&\n\r<>":
            head = line[:i]
            if ch in "<>":
                head = re.sub(r"(?<![^ \t])[0-9]+\Z", "", head)
            return head.strip() or None
        i += 1
    return None


def _gate_line(value):
    """The command a gate key's `value` names, or None: a value that is not text, is empty,
    or is still a `{{PLACEHOLDER}}` names none."""
    if not isinstance(value, str) or "{{" in value or not value.strip():
        return None
    return value.strip()


def _gate_run(command, gate):
    """True when the line `command` is `gate` exactly, alone or followed by one
    output-trimming pipe (_TRIMMING_PIPE)."""
    line = command.strip()
    return line == gate or (line.startswith(gate)
                            and bool(_TRIMMING_PIPE.match(line, len(gate))))


def _integration_gate(command, config):
    """True when the line `command` is the configured integration gate, alone or followed by
    one trimming pipe: a denied one is told that `review_commands` is the opt-in (#1770)."""
    gate = _gate_line(config.get(_INTEGRATION_GATE_KEY))
    return bool(gate) and _gate_run(command, gate)


def _check_wait(command):
    """True when the line `command` is exactly `python3 scripts/pr_wait.py <number>`, with at
    most one `--timeout N` and one `--interval N` after the number, every word an unquoted
    literal and every number literal digits (#299), within the helper's bounds: --timeout
    from 1 to _CHECK_WAIT_MAX_TIMEOUT, --interval at least _CHECK_WAIT_MIN_INTERVAL (#328;
    _check_wait_bounds names them in the denial). The line holds nothing else: no
    redirection, pipe, operator, substitution, expansion, assignment, option to python3, or
    other spelling of the path, so a reviewer runs the wait as it runs a gate, from the
    checkout of the head it reviews, and the helper's bounds hold. A line whose first two
    whitespace-separated words are not exactly `python3 scripts/pr_wait.py` returns before any
    lexing, so every other command a reviewer runs costs what it did without this check; the
    full check below decides every line that passes this one."""
    options = _check_wait_options(command)
    return options is not None and _check_wait_in_bounds(options)


def _check_wait_options(command):
    """The options of the line `command`, as {name: seconds}, when the line has the shape
    _check_wait allows, whatever the values; else None. A value is compared as a number, so
    leading zeros (`--timeout 0570`) mean what they mean to the helper (#328)."""
    if command.split(None, 2)[:2] != ["python3", _CHECK_WAIT_SCRIPT]:
        return None
    words = _review_words(command)
    if not words or any(quoted for _, _, quoted in words):
        return None
    line = [text for text, _, _ in words]
    if line[:2] != ["python3", _CHECK_WAIT_SCRIPT] or len(line) < 3 or not _digits(line[2]):
        return None
    options = line[3:]
    if len(options) % 2:
        return None
    names = options[0::2]
    if not (len(set(names)) == len(names) and set(names) <= _CHECK_WAIT_OPTIONS
            and all(map(_digits, options[1::2]))):
        return None
    return {name: _seconds(value) for name, value in zip(names, options[1::2])}


def _release_notes(command):
    """True when the line `command` is exactly `python3 scripts/release_notes.py <version>`,
    followed, in any order, by at most one `--ref <commit-ish>`, one `--repo <owner/name>`,
    one `--unreleased` (#457), one `--title` (#465), and, with `--title`, one
    `--description <text>`, each option and its value as separate words (#446). Every word is
    an unquoted literal, as the lexer's quoted flag reports, except the `--description` value,
    which may be quoted but is never empty and never starts with `-`, and, unquoted, matches
    _RELEASE_NOTES_LITERAL_TEXT; the version and the other values have the shapes in
    _RELEASE_NOTES_VERSION and _RELEASE_NOTES_OPTIONS. The line holds nothing else: no
    redirection, pipe, operator, substitution, expansion, assignment, option to python3, other
    option to the script (`--help`, `--ref=x`, `--milestone`, an abbreviation), or other
    spelling of the path, so a reviewer reads what the script prints and writes nothing. As in
    _check_wait, a line whose first two whitespace-separated words are not exactly
    `python3 scripts/release_notes.py` returns before any lexing."""
    if command.split(None, 2)[:2] != ["python3", _RELEASE_NOTES_SCRIPT]:
        return False
    words = _review_words(command)
    if not words or len(words) < 3 or any(quoted for _, _, quoted in words[:3]):
        return False
    line = [text for text, _, _ in words]
    if (line[:2] != ["python3", _RELEASE_NOTES_SCRIPT]
            or not _RELEASE_NOTES_VERSION.fullmatch(line[2])):
        return False
    seen, index = set(), 3
    while index < len(words):
        name, _, quoted = words[index]
        if quoted or name in seen:
            return False
        seen.add(name)
        if name in _RELEASE_NOTES_FLAGS:
            index += 1
            continue
        if index + 1 >= len(words):
            return False
        value, _, value_quoted = words[index + 1]
        if name in _RELEASE_NOTES_OPTIONS:
            if value_quoted or not _RELEASE_NOTES_OPTIONS[name].fullmatch(value):
                return False
        elif name in _RELEASE_NOTES_TEXT_OPTIONS:
            if not value.strip() or value.startswith("-"):
                return False
            if not value_quoted and not _RELEASE_NOTES_LITERAL_TEXT.fullmatch(value):
                return False
        else:
            return False
        index += 2
    return not (seen & _RELEASE_NOTES_TEXT_OPTIONS) or "--title" in seen


def _run_tests(command):
    """True when the line `command` is exactly `python3 scripts/run_tests.py`, followed, in any
    order, by one `-s` or `--start-directory <dir>` (required), at most one `-j` or `--jobs
    <n>` and one `--timeout <n>`, any number of `--pattern <glob>` and `--exclude <glob>`
    (#1641), and at most one `--quiet`, a flag that takes no value (_RUN_TESTS_FLAGS, #1856).
    Each option and its value are separate words, the options and numbers unquoted
    literals; the directory is a relative path in the checkout (_RUN_TESTS_PATH, no `..`
    component), and a glob (_RUN_TESTS_PATTERN) holds a glob character only quoted, since
    _review_words refuses an unquoted one. The line holds nothing else: no redirection, pipe,
    operator, substitution, expansion, assignment, option to python3, `--durations` (it writes
    the file it names), `=` form, abbreviation, or other spelling of the path. The Reviewer
    runs the head's runner, as it runs the head's tests (template ADR 0016 amendment of
    2026-12-24). As in _check_wait, a line whose first two whitespace-separated words are not
    exactly `python3 scripts/run_tests.py` returns before any lexing. One literal
    `TEST_TIER=slow` may come first (_SLOW_TIER_LINE, #1668), so the slow tier runs."""
    slow = _SLOW_TIER_LINE.match(command)
    if slow:
        command = command[slow.end():]
    if command.split(None, 2)[:2] != ["python3", _RUN_TESTS_SCRIPT]:
        return False
    words = _review_words(command)
    if not words or any(quoted for _, _, quoted in words[:2]):
        return False
    if [text for text, _, _ in words[:2]] != ["python3", _RUN_TESTS_SCRIPT]:
        return False
    seen = set()
    at = 2
    while at < len(words):
        name, _, name_quoted = words[at]
        if name_quoted:
            return False
        if name in _RUN_TESTS_FLAGS:
            if name in seen:
                return False
            seen.add(name)
            at += 1
            continue
        if at + 1 == len(words):
            return False
        value, _, quoted = words[at + 1]
        at += 2
        if name in _RUN_TESTS_DIRECTORY:
            key, valid = "-s", (not quoted and _RUN_TESTS_PATH.fullmatch(value)
                                and ".." not in value.split("/"))
        elif name in _RUN_TESTS_NUMBERS:
            key, valid = name.lstrip("-")[0], not quoted and _digits(value)
        elif name in _RUN_TESTS_PATTERNS:
            key, valid = None, _RUN_TESTS_PATTERN.fullmatch(value)
        else:
            return False
        if not valid or key in seen:
            return False
        if key:
            seen.add(key)
    return "-s" in seen


def _job_log(command):
    """True when the line `command` is exactly `python3 scripts/job_log.py <job id>`,
    followed, in any order, by at most one `--grep <text>` and at most one of `--tail <n>` and
    `--head <n>`, each option and its value as separate words (#1714). Every word is an
    unquoted literal, the id and the count literal ASCII digits in the helper's shapes
    (_JOB_LOG_ID, _JOB_LOG_COUNT), except the `--grep` text, which may be quoted, is never
    blank, never starts with `-`, and, unquoted, matches _RELEASE_NOTES_LITERAL_TEXT. The line
    holds nothing else: no redirection, pipe, operator, substitution, expansion, assignment,
    option to python3, other option to the script (`--help`, `--tail=3`, an abbreviation), or
    other spelling of the path, no backslash, and no `<>|;&$()#`, backtick, or line break
    even inside quotes (_review_words). The helper bounds what it prints and how long it waits, so the
    line needs no trimming pipe. As in _check_wait, a line whose first two
    whitespace-separated words are not exactly `python3 scripts/job_log.py` returns before
    any lexing."""
    if command.split(None, 2)[:2] != ["python3", _JOB_LOG_SCRIPT] or "\\" in command:
        return False
    words = _review_words(command)
    if not words or len(words) < 3 or len(words) % 2 == 0:
        return False
    if any(quoted for _, _, quoted in words[:3]):
        return False
    line = [text for text, _, _ in words]
    if line[:2] != ["python3", _JOB_LOG_SCRIPT] or not _JOB_LOG_ID.fullmatch(line[2]):
        return False
    side = text = False
    for (name, _, name_quoted), (value, _, quoted) in zip(words[3::2], words[4::2]):
        if name_quoted:
            return False
        if name in _JOB_LOG_COUNTS:
            if side or quoted or not _JOB_LOG_COUNT.fullmatch(value):
                return False
            side = True
        elif name in _JOB_LOG_TEXTS:
            if text or not value.strip() or value.startswith("-"):
                return False
            if not quoted and not _RELEASE_NOTES_LITERAL_TEXT.fullmatch(value):
                return False
            text = True
        else:
            return False
    return True


def _seconds(digits):
    """The number a word of ASCII digits names; a number of more than 18 digits counts as
    one past any bound, without converting it (Python limits int() on long strings)."""
    value = digits.lstrip("0") or "0"
    return int(value) if len(value) <= 18 else 10 ** 18


def _check_wait_in_bounds(options):
    """True when the wait's options hold scripts/pr_wait.py's bounds (#328)."""
    return (1 <= options.get("--timeout", 1) <= _CHECK_WAIT_MAX_TIMEOUT
            and options.get("--interval", _CHECK_WAIT_MIN_INTERVAL) >= _CHECK_WAIT_MIN_INTERVAL)


def _check_wait_bounds(command):
    """True when the line `command` has the shape _check_wait allows but a value
    scripts/pr_wait.py refuses with exit 3; the denial then names the bounds, so the reviewer
    learns them before the call (#328)."""
    options = _check_wait_options(command)
    return options is not None and not _check_wait_in_bounds(options)


def _review_script(command, config, is_script):
    """True when the line `command` is `python3 scripts/<name>.py`, alone or followed by
    literal arguments, as a `review_commands` entry names it: the entry's words exactly, or,
    when its last word is `*`, followed by any literal arguments (template ADR 0021, #298).
    The line and the entry pass the shape checks of every entry (_review_words); `python3` and
    the path are unquoted literals (the lexer's quoted flag, not a shape compared with the
    text: a shape writes each quoted or escaped character as `q`, #448), with no option to
    python3 and no assignment before it; the path is one file name ending in `.py` directly
    under `scripts/` (no `..`, `./`, absolute path, or subdirectory), and not the wait, which
    keeps its own checks (_check_wait). Last, `is_script` (supplied by the adapter) must
    report that path a regular file of the checkout the command runs in, reached through no
    symlink; without it the form is never allowed. A line whose first two words are not
    `python3 scripts/...` returns before any lexing, so every other command a reviewer runs
    costs what it did without this check. An argument may hold a refused character inside
    quotes (`--title "fix(x): it's"`, _shell_read_characters, #1223): the script gets it as
    text, while a `$` or a backtick inside double quotes still refuses the line."""
    head = command.split(None, 2)[:2]
    if (len(head) < 2 or head[0] != "python3"
            or not head[1].startswith(_REVIEW_SCRIPT_DIRECTORY) or is_script is None):
        return False
    entries = config.get("review_commands")
    if not isinstance(entries, list):
        return False
    words = _review_words(command, quoted_text=True)
    if not words or any(quoted for _, _, quoted in words[:2]):
        return False
    line = [text for text, _, _ in words]
    if line[0] != "python3" or not _repository_script(line[1]):
        return False
    for entry in entries:
        if not isinstance(entry, str):
            continue
        pattern = _review_words(entry, pattern=True)
        if not pattern:
            continue
        texts = [text for text, _, _ in pattern]
        prefix = texts[-1] == "*"
        if prefix:
            texts = texts[:-1]
        if (len(texts) < 2 or texts[0] != "python3" or not _repository_script(texts[1])
                or any(quoted or any(ch in text for ch in _PATTERN_CHARACTERS)
                       for text, _, quoted in pattern[:len(texts)])):
            continue  # plain literal words naming a script, with `*` only as the last word
        if _writing_script(texts):
            continue  # never a script that writes, pushes, or merges (template ADR 0023)
        if line[:len(texts)] != texts or (not prefix and len(line) != len(texts)):
            continue
        return bool(is_script(line[1]))
    return False


def _repository_script(path):
    """True when `path` is `scripts/<name>.py`: one file name, no `..` and no other directory,
    and not the wait script (_check_wait)."""
    name = path[len(_REVIEW_SCRIPT_DIRECTORY):]
    return (path.startswith(_REVIEW_SCRIPT_DIRECTORY) and name.endswith(".py")
            and len(name) > len(".py") and "/" not in name and "\\" not in name
            and name not in {".", ".."} and path != _CHECK_WAIT_SCRIPT
            and not any(ch in name for ch in _PATTERN_CHARACTERS))


def _digits(word):
    return word.isascii() and word.isdigit()


def _review_command(command, config, is_script=None):
    """True when the line `command` is one simple command that a `review_commands` entry in
    `config` names (#231): the entry's words exactly, or, when its last word is `*`, followed
    by any literal arguments. Both the line and the entry pass the gates' shape checks: no
    redirection, substitution, expansion, or compound command. A command the allowlist judges
    itself (_PLAIN_READERS, _CHECKED_COMMANDS) keeps its own checks, so an entry naming one
    adds nothing; an entry whose own words name `python3 -m <module>` for a module other than
    json.tool and unittest is the exception. The entry is read as a line is
    (_review_entry_command): a wrapper, a shell, or a path does not hide its command. An entry
    naming a script that writes, pushes, or merges (_writing_script) allows nothing, and a
    command word that is a path (`scripts/x.py`) runs only when `is_script` reports it a
    regular file of the checkout reached through no symlink, never without `is_script`, as in
    _review_script (template ADR 0023). An entry may start with literal assignments, or `env`
    and then them (_entry_assignments): one that sets a refused name or is not literal makes
    the entry allow nothing, and before a command the allowlist judges they are all the entry
    adds, the rest of the line keeping that command's checks (_assigned_line_allowed,
    template ADR 0034). On the line, an operator character inside quotes is the argument's
    text (`-run 'TestA|TestB'`), as in _review_script; a `$` or a backtick refuses the line
    wherever it stands, single quotes included, and an entry keeps the strict check (#1798)."""
    entries = config.get("review_commands")
    if not isinstance(entries, list) or "$" in command or "`" in command:
        return False
    words = _review_words(command, quoted_text=True)
    if not words:
        return False
    for entry in entries:
        if not isinstance(entry, str):
            continue
        pattern = _review_words(entry, pattern=True)
        if not pattern:
            continue
        texts = [text for text, _, _ in pattern]
        prefix = texts[-1] == "*"
        if prefix:
            texts = texts[:-1]
        if not texts or any(quoted or any(ch in text for ch in _PATTERN_CHARACTERS)
                            for text, _, quoted in pattern[:len(texts)]):
            continue  # an entry is plain unquoted words, with `*` only as its last word
        if _writing_script(texts):
            continue  # never a script that writes, pushes, or merges (template ADR 0023)
        line = [text for text, _, _ in words]
        if line[:len(texts)] != texts or (not prefix and len(line) != len(texts)):
            continue
        k = _entry_assignments(texts)
        if k is None or k == len(texts):
            continue  # an assignment that is not literal or sets a refused name, or no command
        if _judged_by_allowlist(texts[k:]):
            # Literal assignments before a command the allowlist judges: the rest of the line
            # keeps that command's own checks (template ADR 0034).
            if k and _assigned_line_allowed(command, words, k):
                return True
            continue
        if not _unquoted_assignments(words, k):
            continue  # `"NAME=v" cmd`, `\NAME=v cmd`: bash runs a quoted word as a program
        entry = _review_entry_command(texts[k:])
        if entry is None:
            continue  # the entry's own words name a wrapper or a shell
        rest = _review_entry_command(line[k:])
        if rest is None or _judged_by_allowlist(rest):
            continue
        name = line[k]
        if "/" in name and (is_script is None or not is_script(name)):
            continue  # a repository path runs only a regular file of the checkout (#331)
        return True
    return False


def _entry_assignments(texts):
    """How many of the words `texts` (a `review_commands` entry's words before `*`) are its
    leading assignments: `NAME=value` words, or `env` and then such words; None when one of
    them is not _LITERAL_ASSIGNMENT or sets a refused name (_refused_assignment), or when the
    word after them starts with `-`. `env` with an option (`env -i`, `env -u X`, `env --`) is
    not this form: it is a wrapper, and adds nothing (#422, template ADR 0034)."""
    k = 1 if len(texts) > 1 and texts[0] == "env" and _assignment_word(texts[1]) else 0
    while k < len(texts) and _assignment_word(texts[k]):
        match = _LITERAL_ASSIGNMENT.match(texts[k])
        if not match or _refused_assignment(match.group(1)):
            return None
        k += 1
    if k and k < len(texts) and texts[k].startswith("-"):
        return None  # `env A=1 -i python3 *`: a dash word after the assignments is no program
    return k


def _refused_assignment(name):
    """True when a `review_commands` assignment may not set the variable `name` (template ADR
    0034): it is in _REFUSED_ASSIGNMENT_NAMES or starts with one of
    _REFUSED_ASSIGNMENT_PREFIXES or ends with one of _REFUSED_ASSIGNMENT_SUFFIXES, compared in
    upper case."""
    name = name.upper()
    return (name in _REFUSED_ASSIGNMENT_NAMES or name.startswith(_REFUSED_ASSIGNMENT_PREFIXES)
            or name.endswith(_REFUSED_ASSIGNMENT_SUFFIXES))


def _unquoted_assignments(words, k):
    """True when the first `k` (text, shape, quoted) `words` of a line, an entry's assignments
    (and `env` before them), are each written unquoted and unescaped, so bash reads them as the
    entry's literal assignments: a quoted or escaped one (`"NAME=v"`, `NAME"=v"`, `\\NAME=v`,
    `NAME='v'`) is a command name to bash, run as a path from the checkout when it holds a `/`,
    or a value that is not literal (template ADR 0034). It reads the lexer's `quoted` flag, not
    the shape: a shape writes each quoted or escaped character as `q`, so `\\q=a/b` has the
    shape of its own text."""
    return not any(quoted for _, _, quoted in words[:k])


def _assigned_line_allowed(command, words, k):
    """True when the line `command`, whose (text, shape, quoted) `words` start with the `k`
    words of an entry's assignments, writes them unquoted and is, after them, a line the allowlist allows
    (_allowlist_denial), so the assignments add nothing but themselves (template ADR 0034)."""
    if not _unquoted_assignments(words, k):
        return False
    head = r"[ \t]+".join(re.escape(text) for text, _, _ in words[:k])
    match = re.match(rf"[ \t]*{head}[ \t]+", command)
    if not match:
        return False
    rest = command[match.end():]
    return bool(rest.strip()) and _allowlist_denial(rest) is None


def _writing_script(words):
    """The name in _WRITING_SCRIPTS that one of `words` (a `review_commands` entry's words, or
    the entry as a string) names, or None: a word whose file name is listed, or whose last
    dotted part names a listed `.py` script (`-m scripts.agent_merge`, `scripts/agent_merge`),
    however the directory before it is spelled (#330, template ADR 0023)."""
    if isinstance(words, str):
        words = words.split()
    for word in words:
        name = word.rsplit("/", 1)[-1].casefold()
        if name in _WRITING_SCRIPTS:
            return name
        module = name.rsplit(".", 1)[-1] + ".py"  # already folded
        if module in _WRITING_SCRIPTS:
            return module
    return None


def _writing_script_entry(command, config):
    """The first `review_commands` entry that names a script in _WRITING_SCRIPTS and whose
    words the line `command` matches, as _review_command matches them, or None; the denial
    then names the entry (#330, template ADR 0023)."""
    entries = config.get("review_commands")
    if not isinstance(entries, list) or not entries:
        return None
    words = _review_words(command)
    if not words:
        return None
    line = [text for text, _, _ in words]
    for entry in entries:
        if not isinstance(entry, str):
            continue
        pattern = _review_words(entry, pattern=True)
        if not pattern:
            continue
        texts = [text for text, _, _ in pattern]
        prefix = texts[-1] == "*"
        if prefix:
            texts = texts[:-1]
        if texts and _writing_script(texts) and line[:len(texts)] == texts and (
                prefix or len(line) == len(texts)):
            return entry
    return None


def _review_entry_command(words):
    """`words` (an entry's words before `*`, or a line) when they name a program directly, for
    _judged_by_allowlist; else None. None when _unwrap_parts strips a wrapper (env, timeout,
    nice, nohup, stdbuf, command, exec, sudo, xargs, ...), whose words may name any command
    (`"env *"`, `"timeout 60 *"`), when nothing is left, or when the program, by basename, is a
    shell (`"bash -c *"`, `"/bin/sh *"`), a command runner (`"flock *"`, `"parallel *"`,
    `"watch *"`, `"script *"`, `"su *"`, `"runuser *"`, `"trap *"`), or a builtin that runs
    text or changes what a name runs (`"eval *"`, `"source *"`, `". *"`, `"alias *"`)."""
    k = 0
    while k < len(words) and _assignment_word(words[k]):
        k += 1
    prefix, command, hidden, spliced = _unwrap_parts(list(words[k:]))
    if prefix or hidden or spliced or not command:
        return None
    name = Path(command[0]).name or command[0]  # `.` has no basename
    if name in _SHELLS | _COMMAND_RUNNERS | _ENVIRONMENT_BUILTINS:
        return None
    return list(words)


def _review_words(line, pattern=False, quoted_text=False):
    """The (text, shape, quoted) words of `line`, as _word_shapes describes them, when it is one
    simple command with no redirection, substitution, expansion, comment, or operator, and an
    unquoted literal command word; else None. Every such character is refused wherever it
    stands, quoted or not, except with `quoted_text`, where only the characters the shell
    reads are (_shell_read_characters, #1223). A line (not a `pattern`, which is an entry) also
    holds no unquoted glob or brace character."""
    read = _shell_read_characters(line) if quoted_text else line
    if read is None or any(ch in _REVIEW_REFUSED for ch in read):
        return None
    words = _lex(line.strip())
    if not words or any(expands for _, expands, _, _ in words):
        return None
    if pattern is False and any(ch in shape for _, _, shape, _ in words
                                for ch in _PATTERN_CHARACTERS):
        return None  # a glob or brace the shell would expand on the line
    name = next((w for w in words if not _assignment_word(w[0])), None)
    if name is None or name[3]:
        return None
    return [(text, shape, quoted) for text, _, shape, quoted in words]


def _shell_read_characters(line):
    """The characters of `line` the shell reads as more than text, for _review_words (#1223):
    every character outside quotes (a backslash and the character it escapes included, so
    `\\;` still counts), each `$` and backtick inside double quotes, escaped or not, and every
    line break or carriage return wherever it stands; None when a quote is left open. Inside
    single quotes, and inside double quotes apart from those, the shell reads nothing, so `(`,
    `)`, `'`, `;`, `|`, `&`, `<`, `>`, and `#` there are the argument's text."""
    read, quote, i = [], None, 0
    while i < len(line):
        ch = line[i]
        if ch in "\n\r":
            read.append(ch)
        elif quote == "'":
            quote = None if ch == "'" else quote
        elif quote == '"':
            if ch == '"':
                quote = None
            elif ch in "$`":
                read.append(ch)
            elif ch == "\\" and i + 1 < len(line):
                i += 1  # `\"` ends no quote; `\$` and `` \` `` count as `$` and a backtick
                if line[i] in "$`\n\r":
                    read.append(line[i])
        elif ch in "'\"":
            quote = ch
        else:
            read.append(ch)
            if ch == "\\" and i + 1 < len(line):
                i += 1
                read.append(line[i])
        i += 1
    return None if quote else "".join(read)


def _judged_by_allowlist(words):
    """True when the command word of `words` (after any assignments) is one the allowlist judges
    itself, compared by basename (`/bin/rm`, `./scripts/sync-claude-skills.sh`), so a
    `review_commands` entry cannot reopen a form it denies. `python3` counts as judged unless
    the words go on to name `-m <module>` for a module the allowlist does not judge."""
    k = 0
    while k < len(words) and _assignment_word(words[k]):
        k += 1
    rest = words[k:]
    if not rest:
        return True
    name = Path(rest[0]).name
    if name == "python3":
        return not (len(rest) >= 3 and rest[1] == "-m" and rest[2] not in _PYTHON_MODULES)
    return name in {Path(word).name for word in _PLAIN_READERS | _CHECKED_COMMANDS}


def _allowlist_denial(command, posted=None):
    """Why the line `command` is not a sequence of plain commands from the read-only allowlist
    (template ADR 0016), or None. Substitutions are judged as lines. `posted` is the place of
    the word a line of one `gh` post may expand (_sole_post), whose substitutions are still
    judged as lines."""
    segments, substitutions, reason = _plain_line(command)
    if reason:
        return reason
    for raw in segments:
        reason = _plain_command(raw, posted)
        if reason:
            return reason
    for sub in substitutions:
        reason = _allowlist_denial(sub)
        if reason:
            return reason
    return None


def _plain_line(cmd):
    """(segments, substitutions, None) for a line made only of simple commands joined by `&&`,
    `||`, `;`, a newline, or `|`; else ([], [], why). Each segment is one simple command with
    each command substitution replaced by _SUBSTITUTED and each redirection operator written as
    a word of its own. Substitutions are the `$(...)` and backtick bodies, those inside an
    unquoted heredoc body too. A segment after `|` that starts with the word `time` is refused:
    bash reads the keyword only at the start of a pipeline, and runs the `time` program there
    (#1240).
    """
    segments, substitutions, buf, pending = [], [], [], []
    quote, i, n = None, 0, len(cmd)
    piped = timed = False  # the segment being read follows `|`; one such starts with `time`

    def flush(pipe=False):
        nonlocal piped, timed
        text = "".join(buf).strip()
        if text:
            timed = timed or (piped and text.split(None, 1)[0] == "time")
            segments.append(text)
            piped = False
        piped = piped or pipe
        buf.clear()

    def refuse(why):
        return [], [], why

    while i < n:
        c = cmd[i]
        if quote == "'":
            buf.append(c)
            quote = None if c == "'" else quote
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            buf.append(cmd[i:i + 2])
            i += 2
            continue
        if c == "$":
            following = cmd[i + 1:i + 2]
            if cmd.startswith("$((", i) or following == "[":
                return refuse("arithmetic expansion")
            if following == "(":
                end = _closing_paren(cmd, i + 2)
                substitutions.append(cmd[i + 2:end])
                buf.append(_SUBSTITUTED)
                i = end + 1
                continue
            if following == "{":
                match = _PLAIN_PARAMETER.match(cmd, i)
                if not match:
                    return refuse("a parameter expansion with an operator")
                buf.append(match.group())
                i = match.end()
                continue
            if quote is None and following == "'":
                end = _ansi_c_end(cmd, i)[0]
                buf.append(cmd[i:end])
                i = end
                continue
            step = 2 if following and following in _SPECIAL_PARAMETERS else 1
            buf.append(cmd[i:i + step])
            i += step
            continue
        if c == "`":
            end = _closing_backtick(cmd, i + 1)
            substitutions.append(cmd[i + 1:end])
            buf.append(_SUBSTITUTED)
            i = end + 1
            continue
        if quote == '"':
            buf.append(c)
            quote = None if c == '"' else quote
            i += 1
            continue
        if c == "#" and _word_starts(buf):
            end = cmd.find("\n", i)  # a comment, as _split reads it
            i = n if end == -1 else end
            continue
        if c in "'\"":
            quote = c
            buf.append(c)
            i += 1
            continue
        if c in "<>" and cmd[i + 1:i + 2] == "(":
            return refuse("process substitution")
        if cmd.startswith("<<", i) and not cmd.startswith("<<<", i):
            match = _HEREDOC.match(cmd, i)
            if not match:
                return refuse("a heredoc whose delimiter the policy cannot read")
            pending.append((match.group(3), bool(match.group(2)), bool(match.group(1))))
            buf.append(" ")
            i = match.end()
            continue
        operator = (next((op for op in _REDIRECTIONS if cmd.startswith(op, i)), None)
                    if c in "<>&" else None)
        if operator:
            reason = _redirection_prefix(buf)
            if reason:
                return refuse(reason)
            buf.append(f" {operator} ")
            i += len(operator)
            continue
        if c == "\n" and pending:
            flush()
            bodies, i = _heredoc_bodies(cmd, i + 1, [(d, dash) for d, _, dash in pending])
            for (body, _), (_, quoted, _) in zip(bodies, pending):
                if quoted:
                    continue
                reason = _expansion_problem(body)
                if reason:
                    return refuse(f"{reason} in a heredoc body")
                substitutions.extend(_body_substitutions(body))
            pending = []
            continue
        if c in ";&|\n":
            pair = cmd[i:i + 2]
            if pair in ("&&", "||"):
                flush()
                i += 2
                continue
            if c == "&":
                return refuse("a background job (&)")
            if pair == "|&":
                return refuse("|&")
            if pair in (";;", ";&"):
                return refuse(f"{pair}, which belongs to case")
            flush(pipe=c == "|")
            i += 1
            continue
        if c in "()":
            return refuse("a subshell, function, or array ( )")
        buf.append(c)
        i += 1
    if quote:
        return refuse("an unclosed quote")
    flush()
    if timed:
        return refuse("time after a pipe, which runs the time program and not the shell keyword")
    return segments, substitutions, None


def _word_starts(buf):
    """True when the next character after `buf` (pieces of a simple command) begins a word, as
    _starts_word reads it: a backslash-newline is gone before bash reads words, and an escaped
    blank (`\\ `) is part of its word."""
    k = len(buf) - 1
    while k >= 0 and buf[k] == "\\\n":
        k -= 1
    return k < 0 or (buf[k][-1:] in (" ", "\t") and not buf[k].startswith("\\"))


def _redirection_prefix(buf):
    """Why the word typed just before a redirection operator is not allowed there, or None.
    A file descriptor number (`2>`) is dropped from `buf`; `{name}>` assigns a variable. Only
    the pieces of the last word are read, so a line of many redirections stays linear."""
    pieces = []
    for piece in reversed(buf):
        escaped = piece.startswith("\\")  # `\ ` and `\<newline>` end no word
        cut = -1 if escaped else max(piece.rfind(" "), piece.rfind("\t"), piece.rfind("\n"))
        pieces.append(piece[cut + 1:])
        if cut >= 0:
            break
    word = "".join(reversed(pieces))
    if word.isdigit():
        remaining = len(word)
        while remaining:
            piece = buf.pop()
            if len(piece) > remaining:
                buf.append(piece[:-remaining])
            remaining = max(0, remaining - len(piece))
    elif word.startswith("{") and word.endswith("}"):
        return "a redirection that assigns a file descriptor variable"
    return None


def _expansion_problem(text):
    """Why expanding `text` (a heredoc body the shell expands) could assign or compute, or
    None: an arithmetic expansion, or a parameter expansion with an operator."""
    i = 0
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text.startswith("$((", i) or text.startswith("$[", i):
            return "arithmetic expansion"
        if text.startswith("${", i) and not _PLAIN_PARAMETER.match(text, i):
            return "a parameter expansion with an operator"
        i += 1
    return None


def _plain_command(raw, posted=None):
    """Why the simple command `raw` (a segment from _plain_line) is not an allowed plain
    command, or None. `posted` is the place among the words of a `gh` command, the line's
    only one, of the text value that may expand (_sole_post): the hidden-body deny judges
    that word."""
    words = _lex(raw)
    if words is None:
        return "a command the policy cannot parse"
    args, redirections, k = [], [], 0
    while k < len(words):
        text, expands, _, quoted = words[k]
        if not quoted and not expands and text in _REDIRECTIONS:
            if k + 1 >= len(words):
                return f"a {text} redirection without a target"
            redirections.append((text, words[k + 1]))
            k += 2
            continue
        args.append(words[k])
        k += 1
    for operator, target in redirections:
        reason = _redirection_denial(operator, target)
        if reason:
            return reason
    if not args:
        return None
    if args[0] == _TIME_KEYWORD:
        # The shell keyword (#1240): bash runs the words after it as the command and prints
        # how long it took, so they are judged as the command alone. Only the bare, unquoted
        # word once: an option (`-p`) and a second `time` are not on the list.
        if words[0] != _TIME_KEYWORD:
            # After a redirection bash runs the time program, not the keyword (#1345).
            return "the time program after a redirection; only the time keyword first"
        args = args[1:]
        if not args:
            return "time without a command to run"
        if args[0][0].startswith("-"):
            return f"time {args[0][0]}, an option; only the bare time keyword is allowed"
    if args[0] == _SLOW_TIER_PREFIX:
        # The slow tier (#1668): the variable only selects which tests run, and only before
        # a unittest form; the rest is judged as that form alone.
        args = args[1:]
        if tuple(args[:3]) != _UNITTEST_WORDS and tuple(args[:4]) != _UNITTEST_PATH_PREFIX:
            return ("TEST_TIER=slow before anything but python3 -m unittest, "
                    "PYTHONPATH=. python3 -m unittest, or the runner's whole line")
    pager = False
    if len(args) > 1 and args[0][:3] == ("MANPAGER=cat", False, "MANPAGER=cat") and (
            args[1][:3] == ("man", False, "man")):
        args, pager = args[1:], True  # the first assignment allowed: a non-interactive pager
    elif tuple(args[:4]) == _UNITTEST_PATH_PREFIX:
        # The second (#1240): `python3 -m unittest` already imports from the working
        # directory, so `PYTHONPATH=.` names no code the command alone could not load.
        args = args[1:]
    name, expands, shape, quoted = args[0]
    if expands:
        return "a command word built by expansion or substitution"
    if quoted:
        return "a quoted or escaped command word"
    if name != "[" and any(ch in shape for ch in _PATTERN_CHARACTERS):
        return f"{name}, a command word with glob or brace characters"
    if name not in _PLAIN_READERS and name not in _CHECKED_COMMANDS:
        return f"{name or 'an empty word'} is not an allowed command"
    if name in _PLAIN_READERS:
        return None
    for place, (text, expands, shape, _) in enumerate(args[1:], 1):
        if expands and not (name == "gh" and place == posted and args == words):
            return f"{name} with an argument the shell expands"
        if shape.startswith(_GLOB_START):
            return f"{name} with an argument that starts with a glob"
    if name == "man":
        return _man_denial([text for text, _, _, _ in args[1:]], pager)
    return _checked_command(name, [text for text, _, _, _ in args[1:]])


def _redirection_denial(operator, target):
    """Why redirecting with `operator` to `target` (a word from _lex) is not allowed, or None.
    Input is read from anywhere; output goes only to a literal temporary path or a device."""
    text, expands, shape, _ = target
    if operator in ("<", "<<<"):
        return None
    if operator in (">&", "<&") and not expands and re.fullmatch(r"\d*-?", text):
        return None
    if operator == "<&":
        return "a <& redirection that is not a file descriptor"
    if text in _OUTPUT_DEVICES and not expands:
        return None
    if not _temporary_path(text, expands, shape):
        return f"a redirection to {text}, which is not a literal path in a temporary directory"
    return None


def _temporary_path(text, expands, shape):
    """True when `text` is a literal path below a temporary directory, with no `..` and no
    `.git` component."""
    if expands or any(ch in shape for ch in "*?["):
        return False
    parts = text.split("/")
    if ".." in parts or ".git" in parts:
        return False
    normal = os.path.normpath(text)
    return any(normal.startswith(root) and normal != root.rstrip("/")
               for root in _TEMPORARY_DIRECTORIES)


def _checked_command(name, args):
    """Why the checked command `name` with literal `args` is not allowed, or None."""
    if name == "git":
        return _git_write(args)
    if name == "gh":
        return _gh_write(args)
    if name == "sort":
        return _sort_denial(args)
    if name == "uniq":
        return _uniq_denial(args)
    if name == "find":
        risky = next((a for a in args if a in _FIND_ACTIONS or a.startswith("-fprint")), None)
        return f"find {risky}, which runs a program or writes a file" if risky else None
    if name == "printf":
        return "printf -v, which sets a variable" if any(a.startswith("-v") for a in args) else None
    if name == "rm":
        return _rm_denial(args)
    if name == "mkdir":
        return _mkdir_denial(args)
    if name == "mktemp":
        return _mktemp_denial(args)
    if name == "python3":
        return _python_denial(args)
    if name == "tail":
        return _tail_denial(args)
    if name == "scripts/sync-claude-skills.sh" and args != ["--check"]:
        return "scripts/sync-claude-skills.sh without exactly --check"
    return None  # cd


def _read_options(args, letters, longs, flags):
    """(options, operands) of `args` as GNU getopt_long reads them, with operands among the
    options (#422, template ADR 0034). Each option is (name, value): `-x` or the long name it
    stands for, value None for a flag. `letters` are the short options that take a value, from
    the rest of the word or the next word (`-ofile`, `-o file`, last in a group: `-uo file`);
    `longs` the long options that take one (`--output=file`, `--output file`); `flags` the
    other long options. A long option may be any unique prefix of a name in `longs | flags`.
    An option that takes a value takes the next word whatever it is, `--` too, so only a `--`
    that is not a value ends the options (`sort --random-source -- -o x` writes x). A long
    option that is unknown or ambiguous takes no value: getopt refuses it, and its next word is
    still read as an option."""
    options, operands, i, n = [], [], 0, len(args)
    names = longs | flags
    while i < n:
        arg = args[i]
        i += 1
        if arg == "--":
            operands.extend(args[i:])
            break
        if arg.startswith("--"):
            name, equals, value = arg.partition("=")
            if name not in names:
                matches = [full for full in names if full.startswith(name)]
                name = matches[0] if len(matches) == 1 else name
            if equals:
                options.append((name, value))
            elif name in longs and i < n:
                options.append((name, args[i]))
                i += 1
            else:
                options.append((name, None))
        elif arg.startswith("-") and arg != "-":
            for k in range(1, len(arg)):
                if arg[k] not in letters:
                    options.append(("-" + arg[k], None))
                    continue
                if k + 1 < len(arg):
                    options.append(("-" + arg[k], arg[k + 1:]))
                elif i < n:
                    options.append(("-" + arg[k], args[i]))
                    i += 1
                else:
                    options.append(("-" + arg[k], None))
                break
        else:
            operands.append(arg)
    return options, operands


def _sort_denial(args):
    """Why `sort <args>` writes a file or runs a program, or None. Its options are read as
    getopt reads them (_read_options), so a `--` that is an option's value does not end them
    (#422)."""
    options, _ = _read_options(args, _SORT_VALUE_LETTERS, _SORT_VALUE_LONGS, _SORT_FLAG_LONGS)
    for name, _ in options:
        if name.startswith("--"):
            if len(name) > 2 and any(risky.startswith(name) for risky in _SORT_RISKY):
                return f"sort {name}, which writes a file or runs a program"
        elif name == "-o":
            return "sort -o, which writes a file"
        elif name == "-T":
            return "sort -T, which writes temporary files into a directory"
    return None


def _python_denial(args):
    """Why `python3 <args>` runs code other than `-m unittest` or a literal script path in a
    temporary directory, or None. Stdin, `-c`, other modules, options, and every other path
    (the repository's scripts, `/dev/stdin`, `/proc/...`) are denied."""
    if args[:2] == ["-m", "unittest"]:
        return None
    if args[:2] == ["-m", "json.tool"] or args[:3] == ["-I", "-m", "json.tool"]:
        return _json_tool_denial(args[args.index("json.tool") + 1:])
    if args and _temporary_path(args[0], False, args[0]):
        return None
    if args and args[0] == _CHECK_WAIT_SCRIPT:
        return (f"{_CHECK_WAIT_SCRIPT}, which runs only alone as the whole line "
                f"python3 {_CHECK_WAIT_SCRIPT} <pr> [--timeout N] [--interval N]")
    if args and args[0] == _RELEASE_NOTES_SCRIPT:
        return (f"{_RELEASE_NOTES_SCRIPT}, which runs only alone as the whole line "
                f"{_RELEASE_NOTES_USAGE}")
    return "python3 without -m unittest or a literal script path in a temporary directory"


def _json_tool_denial(args):
    """Why `python3 -m json.tool <args>` writes a file or reads stdin, or None (#231). Allowed:
    the options in _JSON_TOOL_FLAGS and at most one input file; json.tool writes its second
    operand, and `--` or `-` could make a word an operand the policy did not count."""
    operands = 0
    for arg in args:
        if arg in _JSON_TOOL_FLAGS:
            continue
        if arg.startswith("-"):
            return f"python3 -m json.tool {arg}"
        operands += 1
    return "python3 -m json.tool with an output file" if operands > 1 else None


def _man_denial(args, pager):
    """Why `man <args>` writes, runs a program, formats a file, or pages interactively, or
    None (#231). `pager` is True when `MANPAGER=cat` precedes it; `-P cat`, `-Pcat`,
    `--pager=cat`, or `--pager cat` sets it too, and any other pager is denied."""
    i, options = 0, True
    while i < len(args):
        arg = args[i]
        i += 1
        if options and arg == "--":
            options = False
        elif options and arg.startswith("-") and arg != "-":
            if arg in ("-P", "--pager"):
                if i >= len(args) or args[i] != "cat":
                    return f"man {arg} with a pager other than cat"
                pager, i = True, i + 1
            elif arg in ("-Pcat", "--pager=cat"):
                pager = True
            elif arg.startswith(("-P", "--pager")):
                return f"man {arg}, a pager other than cat"
            elif arg in _MAN_SECTION_OPTIONS:
                if i >= len(args):
                    return f"man {arg} without a section list"
                i += 1
            elif not arg.startswith("--sections=") and arg not in _MAN_FLAGS:
                return f"man {arg}, an option that is not on the read-only allowlist"
        elif arg.startswith("-") or "/" in arg:
            return f"man {arg}, which man reads as a file or an option"
    if not pager:
        return "man without a non-interactive pager; run man -P cat <section> <page>"
    return None


def _tail_denial(args):
    """Why `tail <args>` follows a file, or None: `-f`, `-F`, `--follow` (an abbreviation
    counts), in a short-option group (`-fn`, `-5f`), or the obsolete `+5f` form."""
    for k, arg in enumerate(args):
        if arg == "--":
            return None
        if arg.startswith("--"):
            name = arg.partition("=")[0]
            if len(name) > 2 and "--follow".startswith(name):
                return f"tail {arg}, which follows a file and never ends"
        elif arg.startswith("-") or (k == 0 and re.fullmatch(r"\+[0-9]*[bcl]?f", arg)):
            for letter in arg[1:]:
                if letter in "fF":
                    return f"tail {arg}, which follows a file and never ends"
                if letter in "cns":
                    break
    return None


def _temporary_directory(text):
    """True when `text` is a temporary directory itself (`/tmp`) or a literal path below one."""
    if _temporary_path(text, False, text):
        return True
    return ".." not in text.split("/") and os.path.normpath(text) + "/" in _TEMPORARY_DIRECTORIES


def _mktemp_denial(args):
    """Why `mktemp <args>` creates a file outside the temporary directories, or None. Allowed:
    no template, a literal template below a temporary directory, or a template without `/`
    under `-p <dir>` or `--tmpdir=<dir>` naming a temporary directory."""
    directory, templates, i, options = None, [], 0, True
    while i < len(args):
        arg = args[i]
        i += 1
        if options and arg == "--":
            options = False
        elif options and arg == "-p":
            if i >= len(args):
                return "mktemp -p without a directory"
            directory = args[i]
            i += 1
        elif options and arg.startswith("--tmpdir="):
            directory = arg.partition("=")[2]
        elif options and arg.startswith("-") and arg != "-":
            if arg not in _MKTEMP_FLAGS and not _MKTEMP_FLAG_GROUP.match(arg):
                return f"mktemp {arg}"
        else:
            templates.append(arg)
    if directory is not None and not _temporary_directory(directory):
        return f"mktemp in {directory}, which is not a temporary directory"
    if len(templates) > 1:
        return "mktemp with more than one template"
    if templates and directory is not None and "/" in templates[0]:
        return f"mktemp -p with the template {templates[0]}, which holds a /"
    if templates and directory is None and not _temporary_path(templates[0], False,
                                                                templates[0]):
        return f"mktemp {templates[0]}, which is not a literal path in a temporary directory"
    return None


def _mkdir_denial(args):
    """Why `mkdir <args>` creates something other than literal temporary paths, or None."""
    options = True
    for arg in args:
        if options and arg == "--":
            options = False
        elif options and arg.startswith("-"):
            if arg not in _MKDIR_FLAGS:
                return f"mkdir {arg}"
        elif not _temporary_path(arg, False, arg):
            return f"mkdir {arg}, which is not a literal path in a temporary directory"
    return None


def _uniq_denial(args):
    """Why `uniq <args>` writes a file (a second operand), or None."""
    operands, i, options = 0, 0, True
    while i < len(args):
        arg = args[i]
        i += 1
        if options and arg == "--":
            options = False
        elif options and arg in _UNIQ_VALUE_OPTIONS:
            i += 1
        elif not (options and arg.startswith("-") and arg != "-"):
            operands += 1
    return "uniq with an output file" if operands > 1 else None


def _rm_denial(args):
    """Why `rm <args>` removes something other than literal temporary paths, or None."""
    options = True
    for arg in args:
        if options and arg == "--":
            options = False
        elif options and arg.startswith("-"):
            if arg not in _RM_FLAGS:
                return f"rm {arg}"
        elif not _temporary_path(arg, False, arg):
            return f"rm {arg}, which is not a literal path in a temporary directory"
    return None
