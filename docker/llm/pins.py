"""The pins of eoa-llm: read docker/llm/pins.env, check it, and give the build its arguments.

    python3 docker/llm/pins.py check [--file <pins>] [--arch <machine>] [--all]
    python3 docker/llm/pins.py build-args [--file <pins>] [--arch <machine>]

`check` ends with 0 when every pin the build needs on this architecture is recorded and well
formed (`--all`: every pin, for both architectures). Otherwise it ends with 1 and prints, for
each pin that is the placeholder or malformed, its name, what it is, and the command that
gives its value. `build-args` makes the same check, then prints the build's arguments, one
`--build-arg=NAME=VALUE` per line; no value holds a space or a character a shell reads.

The Makefile's `llm-image` runs `build-args` before any docker command, so an image is never
built from a placeholder. Standard library only: it runs on a host, with no dependency.
"""

from __future__ import annotations

import argparse
import platform
import re
import sys
from pathlib import Path

PINS = Path(__file__).resolve().parent / "pins.env"
PLACEHOLDER = "TO_BE_RECORDED"
MODEL_URL = "https://huggingface.co/{MODEL_REPOSITORY}/resolve/{MODEL_REVISION}/{MODEL_FILE}"

# The server's digest for each machine name `uname -m` and Docker give.
DIGEST_OF = {
    "aarch64": "LLAMA_DIGEST_ARM64",
    "arm64": "LLAMA_DIGEST_ARM64",
    "x86_64": "LLAMA_DIGEST_AMD64",
    "amd64": "LLAMA_DIGEST_AMD64",
}

_DIGEST = r"sha256:[0-9a-f]{64}"
_LICENCE = r"[A-Za-z0-9][A-Za-z0-9.+-]*"
_INDEX = (
    "docker buildx imagetools inspect {LLAMA_REPOSITORY}@{LLAMA_DIGEST_ARM64}"
    " (when it lists the platform linux/amd64, that digest is the index and is this value too;"
    " when it lists no platform it is one manifest, for linux/arm64: take the linux/amd64 digest"
    " that `docker buildx imagetools inspect {LLAMA_REPOSITORY}:server-{LLAMA_TAG}` lists, a tag"
    " recalled and not read, or the one `:server` lists; and keep it only if the server built"
    " from it gives build_info {LLAMA_BUILD} on its /props route)"
)
_FETCH = "curl -fL -o {MODEL_FILE} " + MODEL_URL

# NAME: (the form of a value, what the pin is, the command that gives its value).
RULES: dict[str, tuple[str, str, str]] = {
    "LLAMA_REPOSITORY": (r"[a-z0-9][a-z0-9./-]*", "the server image's repository", ""),
    "LLAMA_BUILD": (r"b[0-9]+-[0-9a-f]{7,40}", "the server's build_info", ""),
    "LLAMA_DIGEST_ARM64": (_DIGEST, "the server image's digest for linux/arm64", _INDEX),
    "LLAMA_DIGEST_AMD64": (_DIGEST, "the server image's digest for linux/amd64", _INDEX),
    "LLAMA_LICENSE": (
        _LICENCE,
        "the SPDX identifier of the server's licence",
        "read the LICENSE file of llama.cpp at the commit of build {LLAMA_BUILD}:"
        " https://github.com/ggml-org/llama.cpp/blob/{LLAMA_COMMIT}/LICENSE",
    ),
    "MODEL_REPOSITORY": (r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", "the Hugging Face repository", ""),
    "MODEL_REVISION": (r"[0-9a-f]{40}", "the snapshot of that repository", ""),
    "MODEL_FILE": (r"[A-Za-z0-9._-]+\.gguf", "the file of weights", ""),
    "MODEL_SHA256": (
        r"[0-9a-f]{64}",
        "the SHA-256 of the file of weights",
        _FETCH + " && shasum -a 256 {MODEL_FILE}",
    ),
    "MODEL_SIZE_BYTES": (
        r"[1-9][0-9]*",
        "the size of the file of weights, in bytes",
        _FETCH + " && wc -c < {MODEL_FILE}",
    ),
    "MODEL_LICENSE": (
        _LICENCE,
        "the SPDX identifier of the model's licence, or a LicenseRef- name",
        "read the LICENSE file of the snapshot:"
        " https://huggingface.co/{MODEL_REPOSITORY}/tree/{MODEL_REVISION}",
    ),
}


def read(path: Path) -> dict[str, str]:
    """The NAME=VALUE lines of a pins file; a line of another form is an error."""
    pins: dict[str, str] = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Z][A-Z0-9_]*)=(\S*)", line)
        if match is None or match.group(1) in pins:
            raise ValueError(f"{path}:{number}: not one NAME=VALUE line, or a name given twice")
        pins[match.group(1)] = match.group(2)
    return pins


def needed(arch: str | None) -> list[str]:
    """The pins a build on `arch` needs: all but the other architecture's digest."""
    if arch is None:
        return list(RULES)
    if arch not in DIGEST_OF:
        raise ValueError(f"no server image is pinned for the architecture {arch!r}")
    other = {name for name in DIGEST_OF.values() if name != DIGEST_OF[arch]}
    return [name for name in RULES if name not in other]


def placeholders(pins: dict[str, str]) -> list[str]:
    return [name for name in RULES if pins.get(name) == PLACEHOLDER]


def problems(pins: dict[str, str], arch: str | None, source: str = str(PINS)) -> list[str]:
    """One message for each needed pin that is missing, the placeholder or malformed."""
    known = {name: pins.get(name, "") for name in RULES}
    known["LLAMA_TAG"], _, known["LLAMA_COMMIT"] = known["LLAMA_BUILD"].partition("-")
    found = []
    for name in needed(arch):
        form, what, how = RULES[name]
        value = known[name]
        if value == PLACEHOLDER or not value:
            state = f"is not recorded ({source} holds {value or 'no value'})"
        elif re.fullmatch(form, value) is None:
            state = f"is {value!r} in {source}, which is not of the form {form}"
        else:
            continue
        message = f"pins: {name} {state}. It is {what}."
        if how:
            message += f" To obtain it: {how.format(**known)}"
        found.append(message)
    for name in sorted(set(pins) - set(RULES)):
        found.append(f"pins: {name} in {source} is no pin of eoa-llm")
    return found


def build_args(pins: dict[str, str], arch: str) -> list[str]:
    """The arguments of the image build, for pins that passed the check."""
    values = {"LLAMA_IMAGE": f"{pins['LLAMA_REPOSITORY']}@{pins[DIGEST_OF[arch]]}"}
    values.update(
        (name, pins[name])
        for name in RULES
        if not name.startswith("LLAMA_DIGEST_") and name != "LLAMA_REPOSITORY"
    )
    return [f"--build-arg={name}={value}" for name, value in values.items()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The pins of eoa-llm (docker/llm/pins.env).")
    parser.add_argument("command", choices=("check", "build-args"))
    parser.add_argument("--file", type=Path, default=PINS)
    parser.add_argument("--arch", default="", help="the machine name; default: this machine's")
    parser.add_argument("--all", action="store_true", help="check the pins of every architecture")
    options = parser.parse_args(argv)
    arch = options.arch or platform.machine()
    try:
        pins = read(options.file)
        found = problems(pins, None if options.all else arch, str(options.file))
    except (OSError, ValueError) as error:
        print(f"pins: {error}", file=sys.stderr)
        return 1
    if found:
        print("\n".join(found), file=sys.stderr)
        print(f"pins: {len(found)} to fix before eoa-llm can be built", file=sys.stderr)
        return 1
    if options.command == "build-args":
        print("\n".join(build_args(pins, arch)))
    else:
        print(f"pins: every pin {'of eoa-llm' if options.all else 'for ' + arch} is recorded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
