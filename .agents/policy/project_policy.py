"""This project's extension of the agent command policy (template ADR 0009, ADR 0003).

Agents run this project's own Docker commands, and no other (maintainer decision of
2026-12-18). `exempt` lifts the template's infrastructure denies for three command forms:

- Compose: `docker compose` with `up`, `down`, `build`, `stop`, `restart`, `kill`, `rm`,
  `create`, `start` or `run`, when its global options name at least one file
  `deploy/compose*.yaml` and only such files, and a project name starting with `eoa-`;
- containers: `docker stop`, `kill`, `rm`, `start` and `restart`, when every named container
  starts with `eoa-`;
- images: `docker image rm` of `eoa-app` tags only.

Anything else stays denied: an unknown option, a project, container or image outside `eoa-`,
`--privileged`, and a word that names the Docker socket, which `RULES` also denies in every
Docker command, the ones the template allows included. Pruning and the human gates are not
exemptable (`policy.EXEMPTABLE`). The make targets this project runs (`it-up`, `it-down`,
`it`, `matrix-local`) are not denied by the template, so they need no exemption.

`exempt` receives one command segment as the policy writes it out: the words of one simple
command, quotes removed, without its runners or leading assignments.
"""
import re
import shlex

from policy import Rule

# The template allows `docker run`, `create` and `exec`; this project denies any Docker or
# Compose command that gives a container the host: `--privileged`, or the Docker socket.
RULES = [
    Rule("deny", r"^docker\b.*(\s--privileged(=|\s|$)|docker\.sock)",
         "A privileged container or a mounted Docker socket gives a container the host; "
         "ask the maintainer (ADR 0003).",
         "docker-host-access"),
]

PROJECT_NAME = re.compile(r"eoa-[a-z0-9][a-z0-9_-]*\Z")
COMPOSE_FILE = re.compile(r"(\./)?deploy/compose[A-Za-z0-9_.-]*\.ya?ml\Z")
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
    try:
        words = shlex.split(segment)
    except ValueError:
        return False
    if any(_escalates(word) for word in words):
        return False
    if rule_id == "compose-lifecycle":
        return _own_compose(words)
    if rule_id == "container-termination":
        return _own_container(words) or _own_image(words)
    return False


def _escalates(word):
    """True for a word that gives a container the host: `--privileged` or the Docker socket."""
    return word.startswith("--privileged") or "docker.sock" in word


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
    return (bool(files) and all(COMPOSE_FILE.match(f) for f in files)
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
