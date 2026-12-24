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
(maintainer decisions of 2026-12-21). Pruning and the human gates are not exemptable
(`policy.EXEMPTABLE`). The make targets this project runs (`it-up`, `it-down`, `it`,
`matrix-local`) are not denied by the template, so they need no exemption.

`exempt` and each rule's pattern receive one command segment as the policy writes it out: the
words of one simple command, quotes removed, then each word that needs it quoted again
(`shlex.quote`), without its runners, its leading assignments, or the program's global
options (`policy._strip_globals`). A word holding a quote, whitespace, a backslash, a `$` or a
backtick is always written in quotes, so a rule that wants a bare word refuses all of them.
A rule's `assignments` pattern sees the leading assignments. Docker's global options (`-H`,
`--host`, `-c`, `--context`, `--config`) reach neither, so this file cannot deny them
(ADR 0003, Known limits).
"""
import re
import shlex

from policy import Rule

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

RULES = [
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
