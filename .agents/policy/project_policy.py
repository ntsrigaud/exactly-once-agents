"""This project's extension of the agent command policy (template ADR 0009, ADR 0003).

Agents run this project's own Docker commands, and no other (maintainer decision of
2026-12-18). `exempt` lifts the template's infrastructure denies for three command forms:

- Compose: `docker compose` with `up`, `down`, `build`, `stop`, `restart`, `kill`, `rm`,
  `create`, `start` or `run`, when its global options name `deploy/compose.yaml` at least
  once and no other file (`COMPOSE_FILES`), and a project name starting with `eoa-`;
- containers: `docker stop`, `kill`, `rm`, `start` and `restart`, when every named container
  starts with `eoa-`;
- images: `docker image rm` of `eoa-app` tags only.

Anything else stays denied: an unknown option, a project, container or image outside `eoa-`,
and every form `RULES` denies, in every Docker command, the ones the template allows
(`docker run`, `create`, `exec`) included: a container given the host (`--privileged`, a
host namespace, an added capability, a device, a security option), the Docker socket, a
`-v` bind source (relative ones included), a `--mount` other than a named volume or a tmpfs,
a volume created with a driver option or another driver, and a command pointed at another daemon
(maintainer decisions of 2026-12-21); and, in every Compose command, `docker-compose`
included, a file on standard input (`-f -`, `--file -`, `-f-`, `--file=-`) or any other bare
`-` among the options before the verb (ticket #138, `_COMPOSE_FILE_ON_STDIN`); and a Compose
lifecycle command with, among those options, a quoted word that holds a space, an option's
value or an option with its value, or an option word in quotes for any other reason
(ticket #141, `_COMPOSE_QUOTED_OPTION_VALUE`). Pruning and the human gates are not exemptable
(`policy.EXEMPTABLE`). The make targets this project runs (`it-up`, `it-down`, `it`,
`matrix-local`) are not denied by the template, so they need no exemption.

`exempt` and each rule's pattern receive one command segment as the policy writes it out: the
words of one simple command, quotes removed, then each word that needs it quoted again
(`shlex.quote`), without its runners, its leading assignments, or the program's global
options (`policy._strip_globals`). A word holding a quote, whitespace, a backslash, a `$` or a
backtick is always written in quotes, so a rule that wants a bare word refuses all of them.
A rule's `assignments` pattern sees the leading assignments. Docker's global options (`-H`,
`--host`, `-c`, `--context`, `--config`) are in neither. The policy does not ask an `exempt`
without a `globals` parameter, like this one, about a command that has one, so
`docker -H tcp://other stop eoa-x` stays denied. What the template allows by itself (`ps`,
`run`) is allowed with them: no rule here has a `globals` pattern (ADR 0003, Known limits).
"""
import re
import shlex

from policy import Rule, _RUN_WITHOUT_DEPS

# `-v` sources: named volumes only (maintainer decisions of 2026-12-21, ADR 0003). A source
# is allowed only when it is a named volume (Docker's volume-name syntax, no `/`). Every bind
# source is denied: an absolute path (`/`, `/proc/1/root/run`, `/etc`, `/dev`, `/tmp/...`),
# `~`, `..`, and a relative path (`./`, `.`, `./data`, `data/x`), which resolves against the
# shell's working directory, one a `cd`, `pushd` or `env -C` before the command moves
# anywhere. The bind mounts the experiments need are declared in `deploy/compose.yaml`.
_NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
_ALLOWED_SOURCE = _NAME

# `-v SRC:DST`, `-vSRC:DST`, `-v=SRC:DST`, a short-option cluster ending in `v` (`-itv`),
# `--volume SRC:DST` and `--volume=SRC:DST`. A value the segment writes in quotes (one with a
# quote, whitespace, a backslash, `$` or a backtick) is denied, with or without a `:`. A bare
# value's source runs to the first `:`, and a bare value without one (`-v /dst`, an anonymous
# volume, or `down -v --remove-orphans`) is no bind mount.
_VOLUME_OPTION = r"(?:--volume|-[A-Za-z]*v)"
_VOLUME = (rf"(?<=\s){_VOLUME_OPTION}(?:=|\s+|(?=[^=\s]))"
           rf"(?:['\"]|(?=[^\s'\":]*:)(?!{_ALLOWED_SOURCE}:))"
           rf"|(?<=['\"]){_VOLUME_OPTION}")

# `--mount X` and `--mount=X`: allowed only when X is a bare word whose fields (Docker reads
# them as CSV, keys in any case) hold a `type=volume` or `type=tmpfs`, no other `type`, no
# `bind-propagation`, `volume-opt` or `volume-driver` key, and a named volume in every
# `source` or `src`. Every other `--mount` is denied: `type=bind`, a missing `type` (Docker's
# default is a volume; denied for simplicity), and a quoted value (maintainer decision of
# 2026-12-21). Bind mounts belong in `deploy/compose.yaml`.
_MOUNT_FIELD = r"[A-Za-z0-9_@%+=:./-]*"
_MOUNT_BEFORE = rf"(?:{_MOUNT_FIELD},)*"
_MOUNT_FIELD_END = r"(?=[,\s]|$)"
_MOUNT_TYPES = rf"(?:volume|tmpfs){_MOUNT_FIELD_END}"
_ALLOWED_MOUNT = (rf"(?i:(?={_MOUNT_BEFORE}type={_MOUNT_TYPES})"
                  rf"(?!{_MOUNT_BEFORE}type=(?!{_MOUNT_TYPES}))"
                  rf"(?!{_MOUNT_BEFORE}(?:bind-propagation|volume-opt|volume-driver)"
                  r"(?=[=,\s]|$))"
                  rf"(?!{_MOUNT_BEFORE}(?:source|src)=(?!{_NAME}{_MOUNT_FIELD_END}))"
                  rf"{_MOUNT_FIELD}(?:,{_MOUNT_FIELD})*(?=\s|$))")
_MOUNT = rf"(?<!\s)--mount|--mount(?!(?:=|\s+){_ALLOWED_MOUNT})"

# `docker volume create`: no driver option in any spelling (`-o x`, `-ox`, `-o=x`, `--opt x`,
# `--opt=x`, a short-option cluster ending in `o`), since a local volume's `device` is a host
# path the daemon mounts; and no driver but `local` (`-d`, `-dX`, `-d=X`, `--driver X`,
# `--driver=X`). `-d` and `-o` are the command's only short options, both taking a value.
_VOLUME_CREATE_OPTION = r"\s'?(?:--opt(?=[=\s']|$)|-(?!d)[A-Za-z]*o)"
_VOLUME_CREATE_DRIVER = (r"\s'?(?:--driver(?:=|\s+)|-d=|-d\s+|-d(?=[^=\s]))"
                         r"(?!local(?=\s|$))")
_HOST_NAMESPACE = r"\s'?--(?:pid|ipc|userns|uts|cgroupns|net|network)(?:=|\s+)host(?=[\s']|$)"
_HOST_OPTION = r"\s'?--(?:privileged|cap-add|device|device-cgroup-rule|security-opt)(?=[=\s']|$)"

# Variables that point Docker at another daemon, or a name the policy cannot read
# (`DOCKER_$x=`, `$(cmd)=`).
_DAEMON_VARIABLES = (r"\ADOCKER_(?:HOST|CONTEXT|CONFIG)(?:\[|\+?=|\Z)"
                     r"|\A(?![A-Za-z_][A-Za-z0-9_]*(?:\[|\+?=|\Z))")

# A Compose file on standard input (ADR 0003, amended on 2026-12-24, ticket #138, and on
# 2026-12-29, ticket #240). This rule denies a Compose command with a bare `-` word among its
# options before the verb, the value of `-f` or of any other option, and the attached
# spellings `-f-`, `-f=-` and `--file=-`, whatever the verb. Since v0.38.0 the template's
# `compose-lifecycle` rule reads a bare `-` as an option's value and denies the lifecycle verb
# after it (ntsrigaud/skills#1796). It takes the first word after a flag, after `--` or after
# an option's value for the verb, though, and reads no further, where Compose skips one word
# after `--` and after `--parallel -1` and runs the verb behind it (tested, ADR 0003):
# `docker compose -- y -f - up -d` and `docker compose --parallel -1 y -f - up -d` are allowed
# for any project without this rule (ntsrigaud/skills#2067, the reason that remains). Remove
# it when that is fixed and the installed template denies the forms of `STILL_OPEN_FORMS` in
# `tests/test_project_policy.py` itself (`test_the_template_still_allows_the_open_forms`
# fails); the forms of `OTHER_VERB_FORMS` there are then allowed again (ADR 0003).
#
# Where the rule stops reading. A word is read as the policy writes it: bare, or with the
# quoted pieces of `shlex.quote`. After `docker compose` or `docker-compose`, the rule reads a
# run of option words (a word starting with `-`, also inside quotes), each followed by at
# most one word that is not one, which it reads as the option's value, and it stops at the
# first word that is neither: a non-option word right after the program, after an option's
# value, or after an option word that holds its own value (`_COMPOSE_NO_NEXT_WORD`). Nothing
# from that word on is read, so a `-` there (`exec -T postgres psql -f -`,
# `run --rm -T app -`, `logs -f`) is left alone.
#
# The rule must never stop before Compose's verb: when it cannot tell whether an option word
# takes the next word, it reads that word as a value and reads on. Compose's verb is not
# found by the parsing of the options (pflag) but by cobra's lookup of the command
# (`Command.Traverse`, spf13/cobra v1.10.2), which skips the word after every `--` word
# without `=` that is not a flag it knows at that moment, the bare `--` included, and after
# every two-character `-x` word that is not one, `-1` included. So only a word that both
# readings leave without a next word, whatever options the installed Compose declares, is in
# `_COMPOSE_NO_NEXT_WORD`:
# - a `--name=value`: it holds `=`, so cobra skips nothing after it and pflag takes the
#   value inside the word;
# - a `-f` or `-p` with its value attached, with or without `=` (`-fx.yml`, `-f=x.yml`,
#   `-p=eoa-it-1`): it is longer than two characters or holds `=`, so cobra skips nothing
#   after it, and pflag takes the rest of the word as the value of `-f` or `-p`;
# - either of them written whole in quotes, as the policy writes a word whose value holds a
#   space or a quote (`'--file=a b.yml'`, `'-pa b'`), with at least one character after
#   `-f` or `-p`.
# The word after one of these is where cobra looks for the command: the verb, or a word that
# is no command of Compose, after which cobra looks no further. No flag is listed: a flag of
# Compose's documentation (`--dry-run`, `--help`, `-v`) takes no next word only if the
# installed Compose declares it and cobra knows it when it looks for the verb, which the
# rule cannot check. `--` and a `-<digits>` word are not listed either (the second review of
# PR #139: `-- y -f - up -d` was allowed).
#
# The rule over-denies in one shape, and never allows: the verb is read as a value when the
# word before it is an option word outside `_COMPOSE_NO_NEXT_WORD` (an option without a
# value, a flag of Compose or not; `--`; an option value that starts with `-`, as in
# `--parallel -1` or `--profile -x`; a short-option cluster such as `-vf=x.yml`), and the
# command is then denied when a bare `-` stands at an option position after the verb
# (`--dry-run exec -T app -`). That errs towards a deny, the only direction a deny rule can
# err in safely.
_SEGMENT_WORD_REST = r"""(?:"'"|'[^']*'|[^\s'"])*"""
_SEGMENT_WORD_END = r"(?=\s|$)"
_COMPOSE_LONG_NAME = r"--[A-Za-z][A-Za-z0-9-]*="
_COMPOSE_NO_NEXT_WORD = (rf"(?:{_COMPOSE_LONG_NAME}{_SEGMENT_WORD_REST}"
                         rf"|-[fp][^\s'\"]{_SEGMENT_WORD_REST}"
                         rf"|'{_COMPOSE_LONG_NAME}[^']*'{_SEGMENT_WORD_REST}"
                         rf"""|'-[fp](?:[^']+'|'"'"){_SEGMENT_WORD_REST})"""
                         rf"{_SEGMENT_WORD_END}")
_COMPOSE_OPTION = (rf"(?:{_COMPOSE_NO_NEXT_WORD}"
                   rf"|(?!{_COMPOSE_NO_NEXT_WORD})(?='?-){_SEGMENT_WORD_REST}"
                   rf"(?:\s+(?!'?-)(?=\S){_SEGMENT_WORD_REST})?)"
                   rf"{_SEGMENT_WORD_END}")
_COMPOSE_STDIN = rf"(?:-|-[A-Za-z]*f=?-|--file=-){_SEGMENT_WORD_END}"
_COMPOSE_FILE_ON_STDIN = (rf"^(?:docker-compose|docker\s+compose)(?:\s+{_COMPOSE_OPTION})*"
                          rf"\s+{_COMPOSE_STDIN}")

# A Compose lifecycle command with a quoted option value (ADR 0003, amended on 2026-12-24,
# ticket #141, and on 2026-12-29, ticket #240). Since v0.38.0 the template also reads the
# words as the shell splits them (ntsrigaud/skills#1803), so it matches a lifecycle verb after
# such a word by itself. The rule stays for what is allowed without it: on any project, a verb
# behind a word that Compose skips, after a quoted value (`-f 'my file.yml' -- y down`,
# ntsrigaud/skills#2067); and the project's own stack with a `--profile` value of this class,
# which `exempt` lifts from the template's deny (`OWN_PROJECT_FORMS` in
# `tests/test_project_policy.py`). The `--dry-run` shapes (`--dry-run 'a b' down`) are allowed
# without it too, and harmless: Compose prints its usage there.
#
# The rest of this paragraph is the template's pattern over the segment, which is all it had
# before v0.38.0. It reads the segment's characters, not
# the shell's words: before the verb, an option word is a run without whitespace that starts
# with `-` (`-\S+`), and each may be followed by one value, a run without whitespace that
# does not start with `-` (`[^-\s]\S*`). The segment writes a word in quotes when it holds a
# character outside `A-Za-z0-9_@%+=:,./-` (`shlex.quote`), and a word in quotes starts with
# `'`. So that pattern does not reach the verb after:
# - a word with whitespace inside its quotes, which is no run without whitespace: an
#   option's value (`-p 'a b'`, `-p "a b"`, `-p $'a b'`, `-p a\ b`) or an option and its
#   value in one word (`'--profile=a b'`, `'-f -'`);
# - an option word in quotes for any other reason (`--file="x(1).yml"`, `--file="$HOME/x"`,
#   `--project-name="it's"`, `--file=café.yml`, a `;`, `&`, `*`, `~` or backquote in the
#   value): it starts with `'`, so the template's rule reads it at best as the value of the
#   option word before it, and not at all when it comes first, after a value or after
#   another such word.
# A value in quotes without whitespace, alone after its option word (`-p "$X"`,
# `-f "x(1).yml"`), is a value to the template's rule too, which reaches the verb. This rule
# reads the words whole (`_SEGMENT_WORD_REST`) and an option word inside its quotes too
# (`_COMPOSE_OPTION`): it denies a Compose command whose options before the verb hold a word
# with whitespace inside its quotes, an option word or an option's value, or an option word
# in quotes, wherever the template's rule reads that word or not, when the verb is one the
# template's rule names (`COMPOSE_LIFECYCLE_VERBS`, and `run` without its `--no-deps`
# option, the template's own `_RUN_WITHOUT_DEPS`). A read verb keeps its decision, as the
# template allows it with any project and file. Removing the rule needs the fix of
# ntsrigaud/skills#2067 and a decision recorded in ADR 0003, on the forms named above that
# are then allowed.
# `_RUN_WITHOUT_DEPS` is a private name of the template: if an update renames
# it, `load_project_policy` raises on this file and every test of the project policy fails
# in the template-update pull request.
#
# Where the rule reads. The options before the verb are read as `compose-file-on-stdin` reads
# them, above (`_COMPOSE_OPTION`): a run of option words, each followed by at most one word
# that is not one, its value; when the rule cannot tell whether an option word takes the next
# word, it reads that word as a value and reads on. The verb is the word after that run, and
# nothing after a word that is neither an option word, a value, nor a verb of the list is
# read: a quoted argument after the verb (`exec app sh -c 'echo a b'`, `stop 'a b'`) and a
# lifecycle verb's name after a read verb (`-p 'a b' exec app stop`) are left alone. A word
# in quotes that is no option word (it does not start with `'-`), with a space or not,
# where Compose looks for its command (right after the program, after an option's value, or
# after an option word of `_COMPOSE_NO_NEXT_WORD`) is no option value and is not read
# either: Compose finds no command in it and looks no further (ADR 0003, the passage of
# ticket #138). A word with `$` there is not allowed for all that: the policy asks the
# maintainer (`docker compose "$X" down`).
#
# The rule over-denies in the shapes the reading-on gives, and never allows: a word with a
# space after an option without a value (`--dry-run 'a b' down`), where Compose looks for its
# command and finds none; and a read verb, or any other word, read as the value of the
# option word before it (`--dry-run`, `--`, `-1`, a short-option cluster), when a word with
# a space or an option word in quotes stands among the options before it or among its own,
# and a lifecycle verb's name at an option position after it (`-p 'a b' --dry-run ps start`,
# `-p 'a b' --dry-run foo down`, `--dry-run exec -T 'a b' stop`,
# `--file="x(1).yml" --dry-run ps start`). The template's rule denies the second shape
# itself when every word is one it reads.
COMPOSE_LIFECYCLE_VERBS = "down|stop|restart|build|kill|rm|up|create|start|pause|unpause|scale|watch"
_SEGMENT_WORD_WITHOUT_SPACE = r"""(?:"'"|'[^'\s]*'|[^\s'"])*"""
_SEGMENT_SPACED_WORD = (rf"{_SEGMENT_WORD_WITHOUT_SPACE}'[^'\s]*\s[^']*'"
                        rf"{_SEGMENT_WORD_REST}{_SEGMENT_WORD_END}")
# An option word with its value, when one of the two holds whitespace inside its quotes, or
# when the option word is in quotes (`'-`).
_COMPOSE_UNREAD_OPTION = (rf"(?=(?:{_SEGMENT_WORD_REST}\s+)?{_SEGMENT_SPACED_WORD}|'-)"
                          rf"{_COMPOSE_OPTION}")
_COMPOSE_QUOTED_OPTION_VALUE = (
    rf"^(?:docker-compose|docker\s+compose)(?:\s+{_COMPOSE_OPTION})*"
    rf"\s+{_COMPOSE_UNREAD_OPTION}(?:\s+{_COMPOSE_OPTION})*"
    rf"\s+(?:{COMPOSE_LIFECYCLE_VERBS}|{_RUN_WITHOUT_DEPS}){_SEGMENT_WORD_END}")

RULES = [
    Rule("deny", _COMPOSE_FILE_ON_STDIN,
         "A Compose command that takes its file from standard input (-f -, --file -, -f-, "
         "--file=-), or gives a bare - to another option before the verb, is denied whatever "
         "the verb and the project: a file on standard input is never deploy/compose.yaml. "
         "Name deploy/compose.yaml with -f, or ask the maintainer (ADR 0003).",
         "compose-file-on-stdin"),
    Rule("deny", _COMPOSE_QUOTED_OPTION_VALUE,
         "A Compose lifecycle command with, among its options before the verb, a word that "
         "holds whitespace (a quoted value such as -p 'a b' or -f 'my file.yml', an option "
         "and its value in one quoted word such as '--profile=a b') or an option word with a "
         "character other than ASCII letters, digits and _@%+=:,./-, quoted or not "
         "(--file=\"x(1).yml\", --file=\"$HOME/x.yml\", --file=café.yml, '--ansi(1)'), is "
         "denied whatever the project: the policy cannot read such a word as written, so "
         "the template's rule can miss the verb after it. Write each option and its value as "
         "plain separate words, of those characters only, or ask the maintainer to run the "
         "command (ADR 0003).",
         "compose-quoted-option-value"),
    Rule("deny", rf"^docker\b.*(?:{_HOST_OPTION}|{_HOST_NAMESPACE})",
         "A privileged container, a host namespace, an added capability, a device or a "
         "security option gives a container the host; ask the maintainer (ADR 0003).",
         "docker-host-access"),
    Rule("deny", r"^docker\b.*docker\.sock",
         "Mounting the Docker socket gives a container the host; ask the maintainer "
         "(ADR 0003).",
         "docker-socket"),
    Rule("deny", rf"^docker\b.*(?:{_VOLUME}|{_MOUNT})",
         "-v takes only a named volume (eoa-cache:/c) or an anonymous one (/c), with no "
         "quote, space, backslash, $ or backtick; --mount takes only type=volume with a "
         "named volume, or type=tmpfs. A bind mount, relative ones included, can reach the "
         "host: declare it in deploy/compose.yaml, or ask the maintainer (ADR 0003).",
         "docker-mount-source"),
    Rule("deny", rf"^docker\s+volume\s+create\b.*(?:{_VOLUME_CREATE_OPTION}"
                 rf"|{_VOLUME_CREATE_DRIVER})",
         "docker volume create takes no driver option and no driver but local: an option "
         "can bind a host path into the volume. Ask the maintainer (ADR 0003).",
         "docker-volume-driver"),
    Rule("deny", r"^docker\b",
         "DOCKER_HOST, DOCKER_CONTEXT and DOCKER_CONFIG point Docker at another daemon; run "
         "Docker on this host's default daemon (ADR 0003).",
         "docker-other-daemon", assignments=_DAEMON_VARIABLES),
    # `export DOCKER_HOST=x; docker ...` is two statements: the export's words are its
    # arguments, not assignments, so a segment rule denies it.
    Rule("deny", r"^(?:export|declare|typeset|readonly|local)\s"
                 r".*\bDOCKER_(?:HOST|CONTEXT|CONFIG)\b",
         "Exporting DOCKER_HOST, DOCKER_CONTEXT or DOCKER_CONFIG points every later Docker "
         "command at another daemon (ADR 0003).",
         "docker-other-daemon-export"),
    Rule("deny", r"^docker\s+context\s+(?:use|create|update|import|rm|remove)(?=\s|$)",
         "Changing the Docker contexts points later Docker commands at another daemon; ask "
         "the maintainer (ADR 0003).",
         "docker-other-daemon-context"),
]
# The segment rules, which `exempt` checks too, so it never exempts a segment they deny.
_SEGMENT_RULES = tuple(re.compile(rule.pattern) for rule in RULES if rule.assignments is None)

PROJECT_NAME = re.compile(r"eoa-[a-z0-9][a-z0-9_-]*\Z")
# The Compose files this project keeps, in the two spellings the exemption accepts (ADR 0003,
# amended on 2026-12-24, ticket #89): a `-f` or `--file` value is compared as written, word for
# word, with no normalisation and no look at the disk. Any other spelling of the same file (an
# absolute path, a `..` or `.` segment, a doubled slash, `.yml`) and any other file under
# `deploy/` is not exempt, so the template's rule denies the command. A new Compose file is
# added here by a decision recorded in ADR 0003.
COMPOSE_FILES = frozenset({"deploy/compose.yaml", "./deploy/compose.yaml"})
CONTAINER_NAME = re.compile(r"eoa-[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
APP_IMAGE = re.compile(r"eoa-app(:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?\Z")

COMPOSE_VERBS = frozenset({"up", "down", "build", "stop", "restart", "kill", "rm", "create",
                           "start", "run"})
CONTAINER_VERBS = frozenset({"stop", "kill", "rm", "start", "restart"})

# Compose global options before the verb: each takes the next word as its value, or an
# attached `--name=value`.
COMPOSE_FILE_OPTIONS = frozenset({"-f", "--file"})
COMPOSE_PROJECT_OPTIONS = frozenset({"-p", "--project-name"})
COMPOSE_OTHER_OPTIONS = frozenset({"--profile"})

# Options of the container verbs: those that take a value, and the flags.
CONTAINER_VALUE_OPTIONS = frozenset({"-t", "--time", "-s", "--signal", "--detach-keys"})
CONTAINER_FLAGS = frozenset({"--force", "--volumes", "--attach", "--interactive"})
CONTAINER_SHORT_FLAGS = frozenset("fvai")
IMAGE_FLAGS = frozenset({"-f", "--force", "--no-prune"})


def exempt(rule_id, segment, config):
    """True when `segment` is one of this project's own Docker commands (module docstring)."""
    if any(rule.search(segment) for rule in _SEGMENT_RULES):
        return False
    try:
        words = shlex.split(segment)
    except ValueError:
        return False
    if rule_id == "compose-lifecycle":
        return _own_compose(words)
    if rule_id == "container-termination":
        return _own_container(words) or _own_image(words)
    return False


def _own_compose(words):
    if words[:2] != ["docker", "compose"]:
        return False
    files, projects, k = [], [], 2
    while k < len(words) and words[k].startswith("-"):
        name, attached, value = words[k].partition("=")
        if not attached:
            if k + 1 >= len(words):
                return False
            value = words[k + 1]
            k += 1
        k += 1
        if name in COMPOSE_FILE_OPTIONS:
            files.append(value)
        elif name in COMPOSE_PROJECT_OPTIONS:
            projects.append(value)
        elif name not in COMPOSE_OTHER_OPTIONS:
            return False
    if k >= len(words) or words[k] not in COMPOSE_VERBS:
        return False
    # Compose reads -f and -p after the verb too; a verb's own -f (rm --force) or -p
    # (run --publish) is written out long here, so neither can name another file or project.
    if any(_names_file_or_project(word) for word in words[k + 1:]):
        return False
    return (bool(files) and all(f in COMPOSE_FILES for f in files)
            and bool(projects) and all(PROJECT_NAME.match(p) for p in projects))


def _names_file_or_project(word):
    if word.startswith("--"):
        return word.partition("=")[0] in ("--file", "--project-name", "--project-directory")
    return word.startswith("-") and ("f" in word or "p" in word)


def _own_container(words):
    if len(words) < 3 or words[0] != "docker" or words[1] not in CONTAINER_VERBS:
        return False
    targets, k = [], 2
    while k < len(words):
        word = words[k]
        k += 1
        name = word.partition("=")[0]
        if name in CONTAINER_VALUE_OPTIONS:
            if "=" not in word:
                k += 1
        elif name in CONTAINER_FLAGS:
            continue
        elif word.startswith("-") and not word.startswith("--") and len(word) > 1:
            if not set(word[1:]) <= CONTAINER_SHORT_FLAGS:
                return False
        elif word.startswith("-"):
            return False
        else:
            targets.append(word)
    if k > len(words):
        return False
    return bool(targets) and all(CONTAINER_NAME.match(t) for t in targets)


def _own_image(words):
    if words[:3] != ["docker", "image", "rm"]:
        return False
    targets = []
    for word in words[3:]:
        if word in IMAGE_FLAGS:
            continue
        if word.startswith("-"):
            return False
        targets.append(word)
    return bool(targets) and all(APP_IMAGE.match(t) for t in targets)
