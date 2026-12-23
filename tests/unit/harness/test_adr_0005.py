"""ADR 0005, Section 5 describes the `versions.json` the harness writes (ticket 3.2, #12).

The ADR freezes the run directory, so its row for `versions.json` names exactly the fields the
code writes: the image's own (`docker/versions.py`) and the harness's (`run.VERSION_FIELDS`).
A field added to one and not to the other fails here. `tests/unit/services/test_contract.py`
pins the rest of the ADR.
"""

from __future__ import annotations

import re
from pathlib import Path

from eoa.harness.run import VERSION_FIELDS

ROOT = Path(__file__).resolve().parents[3]
# The keys `docker/versions.py` writes to the image's `/etc/eoa/versions.json`.
IMAGE_FIELDS = ("base_image", "debian", "python", "uv", "debian_packages", "python_packages")


def adr() -> str:
    found = sorted((ROOT / "docs" / "adr").glob("0005-*.md"))
    assert len(found) == 1, found
    return found[0].read_text(encoding="utf-8")


def test_the_versions_row_names_exactly_the_fields_the_code_writes() -> None:
    row = next(line for line in adr().splitlines() if line.startswith("| `versions.json` |"))
    assert "| harness |" in row
    named = re.findall(r"`([a-z0-9_]+)`", row.split("| harness |")[1])
    assert named == [*IMAGE_FIELDS, *VERSION_FIELDS]


def test_the_image_fields_are_those_the_image_build_writes() -> None:
    source = (ROOT / "docker" / "versions.py").read_text(encoding="utf-8")
    assert tuple(re.findall(r'^        "([a-z_]+)": ', source, re.M)) == IMAGE_FIELDS


def test_the_adr_is_amended_for_ticket_3_2_pending_approval() -> None:
    amended = [line for line in adr().splitlines() if line.startswith("**Amended**: ")]
    ours = [line for line in amended if "#12" in line]
    assert len(ours) == 1, amended
    assert ours[0].startswith("**Amended**: 2026-12-23 (ticket 3.2, #12): `versions.json`")
    assert ours[0].endswith("pending the maintainer's approval")


def test_the_adr_says_where_the_values_come_from_and_where_a_host_keeps_the_runs() -> None:
    text = adr()
    for name in ("EOA_GIT_SHA", "EOA_IMAGE_ID", "EOA_LAUNCHER"):
        assert f"`{name}`" in text
    assert "`experiments/runs/<prefix>/<run_id>/`" in text
    assert "`experiments/runs/<prefix>.incomplete/`" in text
