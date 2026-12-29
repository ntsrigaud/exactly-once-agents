"""The stand-in `docker` of tests/integration/test_reproduce.py works where /tmp is noexec (#216).

Under Compose the runner's only writable path is a tmpfs, and Docker mounts a tmpfs noexec: a
program a test writes there cannot be started, and the shell says "Permission denied". CI's
all-in-one launcher has no such mount, so it does not see this. No mount can be made here; what
holds instead is that the module starts nothing it wrote: the stand-in is a file of this tree, and
nothing under the test's own directory has an execute bit.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
from pathlib import Path
from types import ModuleType

import pytest

INTEGRATION = Path(__file__).resolve().parents[2] / "integration"
STAND_IN = INTEGRATION / "stand_in" / "docker"


@pytest.fixture(scope="module")
def module() -> ModuleType:
    path = INTEGRATION / "test_reproduce.py"
    spec = importlib.util.spec_from_file_location("reproduce_in_the_image", path)
    assert spec is not None and spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def executable(directory: Path) -> list[Path]:
    return [path for path in directory.rglob("*") if path.is_file() and path.stat().st_mode & 0o111]


def test_the_stand_in_is_an_executable_file_of_the_tree(module: ModuleType, tmp_path: Path) -> None:
    grader = module.Grader(tmp_path)
    assert shutil.which("docker", path=grader.env["PATH"]) == str(STAND_IN)


def test_only_the_script_has_the_stand_in_on_its_path(module: ModuleType, tmp_path: Path) -> None:
    before = os.environ["PATH"]
    grader = module.Grader(tmp_path)
    assert grader.env["PATH"] == f"{STAND_IN.parent}{os.pathsep}{before}"
    assert os.environ["PATH"] == before


def test_a_program_that_a_test_s_own_body_writes_fails_that_test(
    module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #222: the fixture looks at what the whole test left, not only at what `Grader` wrote.
    monkeypatch.setenv("EOA_PG_DSN", "postgresql://unused.example.test/")
    body = module.graders(tmp_path / "clean")
    next(body)
    assert list(body) == []
    body = module.graders(tmp_path / "written")
    grader = next(body)
    program = grader.here / "program"
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    program.chmod(0o755)
    with pytest.raises(AssertionError, match="program"):
        next(body)


def test_the_module_starts_nothing_it_wrote(module: ModuleType, tmp_path: Path) -> None:
    grader = module.Grader(tmp_path)
    assert executable(tmp_path) == []
    done = grader.script("check")
    assert done.stdout.startswith("ok       docker: Docker Engine 28.1.1 answers\n"), (
        done.stdout + done.stderr
    )
    assert executable(tmp_path) == []
