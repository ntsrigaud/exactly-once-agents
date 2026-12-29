"""Build the shop's two images only when what they are built from has changed (#246).

    python3 docker/image_inputs.py build <tag> <tries> <wait> [app] [llm]
    python3 docker/image_inputs.py status <tag>
    python3 docker/image_inputs.py plan up|restart <tag> <port> <project> <password's file>

The Makefile's `build`, `up`, `restart`, `status` and `llm-image` run it. The experiment's targets
do not: they build at each run, from `image`.

An image is up to date when its label `eoa.inputs` is the fingerprint of the tree: a SHA-256 over
the Dockerfile, the build's arguments (for eoa-llm, the pins) and each path its COPY instructions
take that the ignore file lets in, with its content and its mode, committed or not. The commit and
a file's time are not in it. An image of an earlier commit with the same fingerprint is given this
commit's tag, so `eoa-app:<commit>` always names an image of that commit's files.

`plan` prints a tag, a port, then the arguments of `docker compose up`. Postgres keeps the accounts
in memory, so while it runs neither command names it: `up` names the application's services, and
the model service when its image has changed; `restart` names the application's services alone,
replaces them even when nothing has changed, and keeps the port.

Ends with 0, or with 1 and the reason. Standard library only, Python 3.9 or later, on the host.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
LABEL = "eoa.inputs"
APP_SERVICES = ("payments", "email", "agent-host", "web")
CONTAINER = (
    '{{index .Config.Labels "com.docker.compose.service"}}'
    " {{.State.Status}} {{.Config.Image}} {{.Image}}"
)
# An image is built again while its files change under the build, at most this often.
BUILDS = 3
# What a shell may export that would build for another platform, or with a builder that leaves the
# image out of Docker's store.
LEFT_OUT = ("DOCKER_DEFAULT_PLATFORM", "BUILDX_BUILDER")
ENV = {name: value for name, value in os.environ.items() if name not in LEFT_OUT}
ENV["DOCKER_BUILDKIT"] = "1"


class Image(NamedTuple):
    name: str
    dockerfile: str
    context: str


IMAGES = {
    "app": Image("eoa-app", "docker/Dockerfile", "."),
    "llm": Image("eoa-llm", "docker/llm/Dockerfile", "docker/llm"),
}


class StopError(Exception):
    """The command cannot go on; its text is the reason."""


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


# --- what an image is built from ------------------------------------------------------------------


def copied(dockerfile: str) -> list[str]:
    """The sources of the COPY instructions that read the context. A form that this does not read
    is refused: an input left out would leave an old image in use."""
    joined = re.sub(r"\\\n", " ", re.sub(r"(?m)^\s*#.*\n", "", dockerfile))
    sources: list[str] = []
    for words in (line.split() for line in joined.splitlines()):
        name = words[0].upper() if words else ""
        options = [word for word in words[1:] if word.startswith("--")]
        if name == "ADD" or (name == "RUN" and any(o.startswith("--mount") for o in options)):
            raise StopError(
                f"docker/image_inputs.py does not read this instruction: {' '.join(words)}"
            )
        if name != "COPY" or any(option.startswith("--from=") for option in options):
            continue
        paths = [word for word in words[1:] if word not in options][:-1]
        if not paths or any(set(path) & set('$["<') for path in paths):
            raise StopError(
                f"docker/image_inputs.py does not read this instruction: {' '.join(words)}"
            )
        sources += paths
    return sources


def rules(ignore_file: Path) -> list[tuple[bool, re.Pattern[str]]]:
    """The lines of a .dockerignore: whether each lets in, and the paths it matches. As in Docker,
    a pattern also matches what is below the directory it names, and the last match decides."""
    found = []
    text = ignore_file.read_text(encoding="utf-8") if ignore_file.exists() else ""
    for line in (each.strip() for each in text.splitlines()):
        if not line or line.startswith("#"):
            continue
        if set(line) & set("[]\\"):
            raise StopError(
                f"docker/image_inputs.py does not read this line of {ignore_file}: {line}"
            )
        forms = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
        parts = re.split(r"(\*\*/|\*\*|\*|\?)", line.lstrip("!").strip("/"))
        form = "".join(forms.get(part, re.escape(part)) for part in parts)
        found.append((line.startswith("!"), re.compile(f"{form}(?:/.*)?", re.S)))
    return found


def fingerprint(image: Image, arguments: list[str], root: Path = ROOT) -> str:
    context = root / image.context
    dockerfile = (root / image.dockerfile).read_bytes()
    own = root / f"{image.dockerfile}.dockerignore"
    ignore = rules(own if own.exists() else context / ".dockerignore")
    # By name, since two COPY instructions may take the same file.
    seen: dict[str, tuple[str, int, bytes]] = {}
    todo: list[Path] = []
    for source in copied(dockerfile.decode()):
        todo += context.glob(source.strip("/"))
    while todo:
        path = todo.pop()
        name, mode = path.relative_to(context).as_posix(), path.lstat().st_mode
        entry = ("directory", stat.S_IMODE(mode), b"")
        if stat.S_ISDIR(mode):
            todo += path.iterdir()
        lets_in = [allows for allows, pattern in ignore if pattern.fullmatch(name)]
        if lets_in and not lets_in[-1]:
            continue
        if stat.S_ISLNK(mode):
            # Its own mode is not the same on Linux and macOS, and means nothing.
            entry = ("link", 0, os.fsencode(os.readlink(path)))
        elif stat.S_ISREG(mode):
            entry = ("file", stat.S_IMODE(mode), path.read_bytes())
        elif not stat.S_ISDIR(mode):
            raise StopError(f"{path} is no file, link or directory: nothing can be built from it")
        seen[name] = entry
    whole = hashlib.sha256()
    fields = [image.name.encode(), dockerfile, json.dumps(arguments).encode()]
    for name in sorted(seen):
        kind, permissions, content = seen[name]
        fields += [os.fsencode(name), f"{kind} {permissions:o}".encode(), content]
    for field in fields:
        whole.update(len(field).to_bytes(8, "big") + field)
    return whole.hexdigest()


def build_arguments(image: Image) -> list[str]:
    """The pins of eoa-llm, which docker/llm/pins.py refuses to give while one is missing."""
    if image.name != "eoa-llm":
        return []
    command = [sys.executable, "-I", "docker/llm/pins.py", "build-args"]
    done = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, text=True, check=False)
    if done.returncode != 0:
        raise StopError("eoa-llm cannot be built: the reason is above")
    return done.stdout.split()


# --- what Docker has ------------------------------------------------------------------------------


def docker(*words: str) -> str:
    """What a short docker command printed."""
    try:
        done = subprocess.run(
            ("docker", *words), env=ENV, capture_output=True, text=True, check=False
        )
    except OSError as error:
        raise StopError(f"docker could not be run: {error}") from None
    if done.returncode != 0:
        raise StopError(f"`docker {' '.join(words[:2])}` failed: {done.stderr.strip()}")
    return done.stdout


def held(reference: str) -> tuple[str, str]:
    """The id of a local image and its fingerprint, each empty when there is none."""
    try:
        said = docker("image", "inspect", "--format", "{{.Id}} {{json .Config.Labels}}", reference)
    except StopError as stop:
        if "no such image" in str(stop).lower():
            return "", ""
        raise
    # The last line: a warning of the client may stand above the answer.
    identifier, _, labels = said.strip().rpartition("\n")[2].partition(" ")
    return identifier, str((json.loads(labels) or {}).get(LABEL, ""))


def twin(image: Image, wanted: str) -> str:
    """The id of an image of this project with this fingerprint under any tag, or nothing."""
    filters = (f"reference={image.name}:*", f"label={LABEL}={wanted}")
    words = [word for each in filters for word in ("--filter", each)]
    return next(iter(docker("image", "ls", "--quiet", "--no-trunc", *words).split()), "")


def why_build(image: Image, tag: str, wanted: str) -> str:
    """Why the image must be built, or nothing when Docker has it."""
    identifier, label = held(f"{image.name}:{tag}")
    if label == wanted or twin(image, wanted):
        return ""
    if not identifier:
        return "Docker has no image of these files"
    return "its files have changed" if label else "that image does not say what it was built from"


# --- the commands ---------------------------------------------------------------------------------


def run(*words: str) -> None:
    if subprocess.run(words, cwd=ROOT, env=ENV, check=False).returncode != 0:
        raise StopError(f"`{' '.join(words[:2])}` failed: the reason is above")


def build(image: Image, tag: str, tries: str, wait: str) -> None:
    reference = f"{image.name}:{tag}"
    arguments = build_arguments(image)
    wanted = fingerprint(image, arguments)
    why = why_build(image, tag, wanted)
    if not why:
        if held(reference)[1] != wanted:
            docker("tag", twin(image, wanted), reference)
        say(f"build: {reference} is up to date, nothing is built")
        return
    for _ in range(BUILDS):
        say(f"build: {reference} is built: {why}")
        run("sh", "docker/pull.sh", tries, wait, image.dockerfile, *arguments)
        label = f"--label={LABEL}={wanted}"
        named = ("-f", image.dockerfile, "-t", reference, image.context)
        run("docker", "build", label, *arguments, *named)
        built = wanted
        arguments = build_arguments(image)
        wanted = fingerprint(image, arguments)
        if built == wanted:
            return
        why = "its files changed during the build"
    raise StopError(
        f"the files of {reference} changed during each of {BUILDS} builds: run it again"
    )


def status(tag: str) -> None:
    for image in IMAGES.values():
        why = why_build(image, tag, fingerprint(image, build_arguments(image)))
        print(f"{image.name}: {'to be built: ' + why if why else 'up to date with the files here'}")


def published(mine: str, port: str) -> str:
    """The port at which the running application is open, or `port` when it is not."""
    web = ("--filter", "label=com.docker.compose.service=web", "--format", "{{.Ports}}")
    found = re.search(r"127\.0\.0\.1:(\d+)->8000/tcp", docker("ps", "--filter", mine, *web))
    return found.group(1) if found else port


def plan(command: str, tag: str, port: str, project: str, password: Path) -> list[str]:
    """The tag and the port for the Compose file, then the arguments of `docker compose up`."""
    mine = f"label=com.docker.compose.project={project}"
    found = docker("ps", "--all", "--quiet", "--no-trunc", "--filter", mine).split()
    lines = docker("inspect", "--format", CONTAINER, *found).splitlines() if found else []
    stack = {service: rest for service, *rest in (line.split() for line in lines)}
    running = [service for service, rest in stack.items() if rest[0] == "running"]
    missing = [service for service in ("postgres", "llm") if service not in running]
    if command == "restart" and missing:
        raise StopError(
            f"{project} runs no {' and no '.join(missing)}: start the shop with `make up`"
        )
    if "postgres" not in running:
        return [tag, port]
    if not (password.exists() and password.stat().st_size):
        raise StopError(
            f"{password} is gone, and Postgres of {project} runs with the password it held: remove"
            " the shop with `make down`, its accounts too, then start it with `make up`"
        )
    if command == "restart":
        return [tag, published(mine, port), "--no-deps", "--force-recreate", *APP_SERVICES]
    say("up: Postgres is running and is left alone, with its accounts")
    if missing or stack["llm"][2] != held(f"eoa-llm:{tag}")[0]:
        return [tag, port, "--no-deps", "llm", *APP_SERVICES]
    # Compose replaces a container whose image has another name, though it is the same image. So
    # after a commit that changed no input, the stack keeps the name it was started with.
    name, _, used = stack.get("web", ["", ""])[1].partition(":")
    if name == "eoa-app" and held(f"eoa-app:{used}")[0] == held(f"eoa-app:{tag}")[0]:
        tag = used
    return [tag, port, "--no-deps", *APP_SERVICES]


def main(words: list[str]) -> int:
    command, *rest = words
    try:
        if command == "build":
            tag, tries, wait, *names = rest
            for name in names or IMAGES:
                build(IMAGES[name], tag, tries, wait)
        elif command == "status":
            status(*rest)
        elif command == "plan":
            what, tag, port, project, password = rest
            print(*plan(what, tag, port, project, Path(password)))
        else:
            raise StopError(f"no command {command}")
    except StopError as stop:
        say(f"{rest[0] if command == 'plan' else command}: {stop}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
