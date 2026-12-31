"""A stand-in for `docker` that keeps images and a Compose stack in a file (#246).

It is no Docker: it holds what the shop's targets rest on, so that a test can say which image was
built and which container is the same one as before. Of Compose it plays `up`, `down`, `ps` and
`logs`. `up` keeps a container that runs the same image under the same name with the same port, and
replaces any other; `--no-deps` with names touches those alone; `--force-recreate` replaces all it
touches. That the real Compose does the same is the maintainer's to see on a machine.

A test may write more containers of a project's services into the state, under `others`: those of
`docker compose run`, or a second one of a service. They are listed after the stack's own, and no
command but `down` touches them.

The environment: STUB_LOG, the calls, one per line; with `.seen` after its name, the password, tag
and port each call was given; with `.env`, the `--env-file` it read; with `.state`, the images and
containers. STUB_FAIL fails each call that holds its text, after STUB_FAIL_AFTER seconds, and
STUB_ENGINE, STUB_INFO, STUB_PROJECT, STUB_PORTS and STUB_LEFT are answers. Each of the first
STUB_EDITS builds changes the file STUB_EDITED.
"""

import json
import os
import re
import sys
import time
from pathlib import Path

SERVICES = ("postgres", "payments", "email", "agent-host", "llm", "web")
STACK = "label=com.docker.compose.project="


def note(suffix, text):
    with open(os.environ["STUB_LOG"] + suffix, "a", encoding="utf-8") as file:
        file.write(text)


def fail(text):
    print(text, file=sys.stderr)
    sys.exit(1)


def after(words, option):
    return words[words.index(option) + 1] if option in words else ""


def image_id(images, name):
    if name not in images:
        fail(f"Error response from daemon: No such image: {name}")
    return images[name]["id"]


def up(words, state, stack):
    images = state["images"]
    named = [word for word in words[words.index("up") + 1 :] if word in SERVICES]
    if named and "--no-deps" not in words:
        fail("stub docker: `up` of some services without --no-deps is not played")
    for service in named or SERVICES:
        tag, port = os.environ["EOA_TAG"], os.environ.get("EOA_APP_PORT", "8000")
        name = f"eoa-{'llm' if service == 'llm' else 'app'}:{tag}"
        wanted = {
            "state": "running",
            "name": name,
            "image": image_id(images, name),
            "port": port if service == "web" else "",
        }
        there = stack.get(service, {})
        if {**there, "id": ""} == {**wanted, "id": ""} and "--force-recreate" not in words:
            continue
        state["made"] += 1
        stack[service] = {**wanted, "id": f"container-{state['made']}"}


def main(words):
    line = " ".join(words)
    note("", line + "\n")
    if "{{.Os}}/{{.Arch" in line:
        # docker/pull.sh: the base images are here (test_make.py has the pulls), so each start of
        # a test takes fewer calls.
        print("linux/arm64")
        return
    seen = (
        os.environ.get(name, "unset") for name in ("EOA_PG_PASSWORD", "EOA_TAG", "EOA_APP_PORT")
    )
    note(".seen", "|".join(seen) + "\n")
    if "--env-file" in words:
        note(".env", Path(after(words, "--env-file")).read_text(encoding="utf-8"))
    if words[0] == "build":
        given = ("DOCKER_BUILDKIT", "DOCKER_DEFAULT_PLATFORM", "BUILDX_BUILDER")
        note(".buildkit", "|".join(os.environ.get(name, "unset") for name in given) + "\n")
    failing = os.environ.get("STUB_FAIL", "")
    if failing and failing in line:
        time.sleep(float(os.environ.get("STUB_FAIL_AFTER", "0")))
        fail(f"stub docker: {line} fails")

    file = Path(os.environ["STUB_LOG"] + ".state")
    empty = {"images": {}, "stacks": {}, "made": 0, "edits": 0}
    state = json.loads(file.read_text()) if file.exists() else empty
    images = state["images"]
    project = (
        after(words, "-p") if words[0] == "compose" else line.partition(STACK)[2].split(" ")[0]
    )
    stack = state["stacks"].setdefault(project, {})
    others = state.setdefault("others", {}).setdefault(project, [])

    if words[0] == "build":
        label = "".join(re.findall(r"--label=eoa\.inputs=(\S+)", line))
        # As with BuildKit's cache, the same inputs give the same image.
        images[after(words, "-t")] = {"id": f"sha256:{label or 'no-label'}", "label": label}
        # Somebody saves a file while the image is built.
        if state["edits"] < int(os.environ.get("STUB_EDITS", "0")):
            state["edits"] += 1
            with open(os.environ["STUB_EDITED"], "a", encoding="utf-8") as edited:
                edited.write("# edited\n")
    elif words[0] == "tag":
        images[words[2]] = next(each for each in list(images.values()) if each["id"] == words[1])
    elif words[:3] == ["image", "inspect", "--format"] and "{{json .Config" in words[3]:
        identifier = image_id(images, words[4])
        label = images[words[4]]["label"]
        # As in Docker 29: the configuration of an image without a label has no key Labels at all,
        # and a template that names it fails.
        config = {"User": "10001:10001", **({"Labels": {"eoa.inputs": label}} if label else {})}
        if ".Config.Labels" in words[3]:
            if not label:
                fail(
                    f"template parsing error: template: :1:{words[3].index('.Labels')}: executing"
                    ' "" at <.Config.Labels>: map has no entry for key "Labels"'
                )
            config = config["Labels"]
        print(identifier, json.dumps(config))
    elif words[:2] == ["image", "ls"]:
        name, label = re.findall(r"reference=(\S+):\* --filter label=eoa\.inputs=(\S+)", line)[0]
        kept = {key: each for key, each in images.items() if key.startswith(f"{name}:")}
        print(*(each["id"] for each in kept.values() if each["label"] == label), sep="\n")
    elif words[0] == "compose" and "up" in words:
        up(words, state, stack)
    elif words[0] == "compose" and "down" in words:
        stack.clear()
        others.clear()
    elif line.startswith("ps -a "):
        print(os.environ.get("STUB_LEFT", ""))
    elif line.startswith("ps --all "):
        print(*(each["id"] for each in (*stack.values(), *others)), sep="\n")
    elif line.startswith("inspect --format {{index .Config.Labels"):
        stacks = state["stacks"].values()
        found = [{"service": key, **each} for one in stacks for key, each in one.items()]
        found += [each for one in state["others"].values() for each in one]
        fields = ["service", "state", "name", "image"]
        # A program that asks which are of `docker compose run` is told; Docker names it so.
        fields += ["oneoff"] if "com.docker.compose.oneoff" in line else []
        for each in found:
            if each["id"] in words:
                print(*({"oneoff": "False", **each}[field] for field in fields))
    elif line == "version --format {{.Server.Version}}":
        print(os.environ.get("STUB_ENGINE", "29.1.3"))
    elif words[0] == "info":
        print(os.environ.get("STUB_INFO", "8 16000000000"))
    elif line.startswith("ps --filter " + STACK + os.environ.get("STUB_PROJECT", "")):
        port = os.environ.get("EOA_APP_PORT", "8000")
        print(os.environ.get("STUB_PORTS", f"127.0.0.1:{port}->8000/tcp"))
    file.write_text(json.dumps(state))


if __name__ == "__main__":
    main(sys.argv[1:])
