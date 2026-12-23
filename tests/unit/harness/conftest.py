"""Fixtures of the harness's unit tests: the fake stack and what a launcher gives the harness."""

from __future__ import annotations

import json
from pathlib import Path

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
