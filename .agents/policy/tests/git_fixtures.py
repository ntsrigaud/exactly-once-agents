"""Git repositories for the script tests, built once per test class from a declared history.

Not a test module (no `test_` prefix): discovery imports it only through the tests using it.

A test that needs a repository declares its history as `Commit`s and asks `repository_copy` for
it in `setUp`. The first test of a class builds the repository: `git init`, every commit
written by one `git fast-import`, and the branch checked out. Every test, that first one
included, gets its own copy (`script_harness.copy_of_fixture`), which no other test sees. A
repository built commit by commit cost several git processes per commit and per test (#1615).

    HISTORY = (Commit("base", "chore: base", files={"README.md": "readme\\n"}),
               Commit("side", "fix(core): x", branch="side", parent="base"))

    def setUp(self):
        self.repo, self.shas = repository_copy(self, HISTORY)

The commits carry fixed dates, so a history gives the same SHAs on every build.
"""
import json
import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from script_harness import QUIET_GIT, copy_of_fixture

IDENTITY = ("t", "t@example.com")
# The first commit's time (2026-01-01T00:00:00Z); each later commit is one second later.
EPOCH = 1767225600
REPOSITORY = "repo"
SHAS = "shas.json"


@dataclass(frozen=True)
class Commit:
    """One commit of a declared history.

    `name` keys its SHA in the result. It goes on `branch`, after that branch's last commit, or
    after the commit named `parent` when one is given (the first commit of a new branch forks
    that way; without a parent it is a root commit). `files` maps a path to its new text, or to
    None to delete it; an empty mapping makes an empty commit. `author` and `committer` are
    (name, email) pairs; the committer defaults to the author.
    """

    name: str
    message: str
    branch: str = "main"
    files: dict = field(default_factory=dict)
    parent: str = None
    author: tuple = IDENTITY
    committer: tuple = None


def _data(text):
    raw = text.encode("utf-8")
    return b"data %d\n" % len(raw) + raw + b"\n"


def _identity(role, person, when):
    name, email = person
    return f"{role} {name} <{email}> {when} +0000\n".encode("utf-8")


def fast_import_stream(history):
    """(the `git fast-import` input for `history`, {commit name: its mark number})."""
    marks = {}
    stream = bytearray()
    for number, commit in enumerate(history, 1):
        if commit.name in marks:
            raise ValueError(f"two commits are named {commit.name!r}")
        if commit.parent is not None and commit.parent not in marks:
            raise ValueError(f"{commit.name!r} names {commit.parent!r}, no earlier commit")
        when = EPOCH + number
        message = commit.message if commit.message.endswith("\n") else commit.message + "\n"
        stream += f"commit refs/heads/{commit.branch}\nmark :{number}\n".encode("utf-8")
        stream += _identity("author", commit.author, when)
        stream += _identity("committer", commit.committer or commit.author, when)
        stream += _data(message)
        if commit.parent is not None:
            stream += f"from :{marks[commit.parent]}\n".encode("utf-8")
        for path, text in sorted(commit.files.items()):
            if not path or "\n" in path or path.startswith('"'):
                raise ValueError(f"{commit.name!r} names a path fast-import would misread: "
                                 f"{path!r}")
            if text is None:
                stream += f"D {path}\n".encode("utf-8")
            else:
                stream += f"M 100644 inline {path}\n".encode("utf-8") + _data(text)
        stream += b"\n"
        marks[commit.name] = number
    return bytes(stream), marks


def _git(args, cwd, env, data=None):
    return subprocess.run(["git", *args], cwd=cwd, env=env, input=data, check=True,
                          capture_output=True, timeout=60)


def build_repository(path, history, *, branch="main"):
    """Make `path` a repository holding `history`, with `branch` checked out; {name: SHA}."""
    stream, marks = fast_import_stream(history)
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, **QUIET_GIT}
    _git(["init", "-q", "-b", branch, str(path)], path, env)
    with tempfile.TemporaryDirectory() as scratch:
        marks_file = Path(scratch) / "marks"
        _git(["fast-import", "--quiet", f"--export-marks={marks_file}"], path, env, stream)
        by_mark = dict(line.split(" ", 1) for line in marks_file.read_text().splitlines())
    if any(commit.branch == branch for commit in history):
        _git(["reset", "-q", "--hard"], path, env)
    return {name: by_mark[f":{number}"] for name, number in marks.items()}


def repository_copy(test, history, *, branch="main"):
    """(a copy of the repository `history` declares, for `test` alone; {name: SHA}).

    The repository is built once per test class, on the first test that asks, and each call
    returns a new copy in a temporary directory the test's cleanup removes.
    """
    def build(directory):
        shas = build_repository(directory / REPOSITORY, history, branch=branch)
        (directory / SHAS).write_text(json.dumps(shas))

    copy = copy_of_fixture(test, build)
    return copy / REPOSITORY, json.loads((copy / SHAS).read_text())
