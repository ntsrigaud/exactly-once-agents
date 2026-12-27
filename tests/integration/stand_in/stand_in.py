"""What the stand-in `docker` beside this file does, for tests/integration/test_reproduce.py.

It answers what scripts/reproduce.sh asks about the machine, and carries out for real, in this
image, every command the script gives to a container. Only the standard library is used.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys


def carry_out(command: list[str], **env: str) -> int:
    return subprocess.run(command, env=os.environ | env, check=False).returncode


def main(args: list[str]) -> int:
    line = " ".join(args)
    state = os.environ["STUB_STATE"]
    if args[0] == "info":
        print("28.1.1|8|16000000000|" + os.uname().machine + "|linux|/|[]")
    elif line == "compose version --short":
        print("2.35.1")
    elif line == "compose up --help":
        print("      --wait-timeout int   Maximum duration in seconds")
    elif args[:2] == ["image", "inspect"]:
        print("sha256:" + "a" * 64, {"aarch64": "arm64", "x86_64": "amd64"}[os.uname().machine])
    elif args[0] == "compose" and args[5] == "up":
        with open(state, "w", encoding="utf-8") as file:
            json.dump({name: os.environ[name] for name in ("EOA_GIT_SHA", "EOA_IMAGE_ID")}, file)
    elif args[0] == "compose" and args[5] == "down":
        shutil.rmtree("/tmp/eoa-grader", ignore_errors=True)
    elif args[0] == "compose" and args[5:8] == ["exec", "-T", "runner"]:
        with open(state, encoding="utf-8") as file:
            told = json.load(file)
        # One run of a cell stands for its 30, to stay within the tier's time.
        one = ["--shard", "1/30"] if "--cell" in args and "--shard" not in args else []
        return carry_out(args[8:] + one, **told)
    elif args[0] == "run":
        mounts = [args[n + 1] for n, each in enumerate(args) if each == "-v"]
        command = args[args.index("runner") + 1 :]
        if mounts:
            host = mounts[0].removesuffix(":/out:z")
            command = [host + each[4:] if each.startswith("/out/") else each for each in command]
        return carry_out(command)
    elif args[0] == "create":
        print("1" * 64)
    elif args[0] not in ("ps", "rm") and args[1] != "ls":
        print("stand-in docker: not expected: " + line, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
