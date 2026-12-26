"""Fixtures of the harness's unit tests: the fake stack and what a launcher gives the harness."""

from __future__ import annotations

import errno
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from harness_fakes import GIT_SHA, IMAGE_ID, IMAGE_VERSIONS, FakeStack


@pytest.fixture
def stack() -> FakeStack:
    return FakeStack()


@pytest.fixture
def image_versions(tmp_path: Path) -> Path:
    """A file as the image's `/etc/eoa/versions.json`."""
    path = tmp_path / "etc-eoa-versions.json"
    path.write_text(json.dumps(IMAGE_VERSIONS), encoding="utf-8")
    return path


@pytest.fixture
def env() -> dict[str, str]:
    """The environment a launcher gives the harness."""
    return {"EOA_GIT_SHA": GIT_SHA, "EOA_IMAGE_ID": IMAGE_ID, "EOA_LAUNCHER": "allinone"}


@pytest.fixture
def disk_full(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """`disk_full(suffix)`: from then on, writing a file whose name ends so fails as on a full disk.

    It stands in for the file system at `Path.open`, which `Path.write_text` goes through, so
    it works whoever runs the tests: a directory without permission stops no write of root, the
    user of the image tier.
    """

    def fail(suffix: str) -> None:
        opened = Path.open

        def open_or_fail(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            if "w" in mode and self.name.endswith(suffix):
                raise OSError(errno.ENOSPC, "No space left on device", str(self))
            return opened(self, mode, *args, **kwargs)

        monkeypatch.setattr(Path, "open", open_or_fail)

    return fail


@pytest.fixture
def disk_fills_at_the_verdict(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """`disk_fills_at_the_verdict()`: from then on a `verdict.json` is opened, then not written.

    `Path.write_text` opens its file for writing, which creates it or empties it, before it
    writes: on a disk that fills then, the write fails and an empty file stays. `disk_full`
    fails at the open, so it leaves no file; this one leaves what a full disk does.
    """

    def fill() -> None:
        write_text = Path.write_text

        def write_or_fill(self: Path, data: str, *args: Any, **kwargs: Any) -> int:
            if self.name == "verdict.json":
                self.touch()
                raise OSError(errno.ENOSPC, "No space left on device")
            return write_text(self, data, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", write_or_fill)

    return fill
