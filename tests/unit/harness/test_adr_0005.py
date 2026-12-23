"""ADR 0005, Section 5 describes the `versions.json` the harness writes (ticket 3.2, #12).

The ADR freezes the run directory, so its row for `versions.json` names exactly the fields the
code writes: the image's own (`docker/versions.py`) and the harness's (`run.VERSION_FIELDS`).
A field added to one and not to the other fails here. `tests/unit/services/test_contract.py`
pins the rest of the ADR.

Section 5 also says what a copy of `make matrix` leaves on a host. Its statements are pinned
here; the recipe itself is pinned by `docker/tests/test_make.py` and `test_makefile.py`, since
the image this tier runs in holds no Makefile.

Only the fields and the layout are pinned. The `**Amended**:` line and its state (pending, then
accepted by the maintainer) are the ADR's own business: no test here reads them.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from eoa.harness.run import VERSION_FIELDS

ROOT = Path(__file__).resolve().parents[3]
# The keys `docker/versions.py` writes to the image's `/etc/eoa/versions.json`.
IMAGE_FIELDS = ("base_image", "debian", "python", "uv", "debian_packages", "python_packages")


PENDING = "pending the maintainer's approval"


def adr() -> str:
    found = sorted((ROOT / "docs" / "adr").glob("0005-*.md"))
    assert len(found) == 1, found
    return found[0].read_text(encoding="utf-8")


def accepted(text: str) -> str:
    """`text` as it reads once the maintainer accepted the amendment: no pending mark."""
    return re.sub(rf"[;,]? ?{re.escape(PENDING)}", "", text)


def versions_fields(text: str) -> list[str]:
    row = next(line for line in text.splitlines() if line.startswith("| `versions.json` |"))
    assert "| harness |" in row
    return re.findall(r"`([a-z0-9_]+)`", row.split("| harness |")[1])


def names_the_sources_and_the_layout(text: str) -> bool:
    wanted = (
        "`EOA_GIT_SHA`",
        "`EOA_IMAGE_ID`",
        "`EOA_LAUNCHER`",
        "`experiments/runs/<prefix>/<run_id>/`",
        "`experiments/runs/<prefix>.incomplete/`",
    )
    return all(each in text for each in wanted)


def names_what_a_copy_leaves_on_the_host(text: str) -> bool:
    """What `make matrix` and `make cell` leave under `experiments/runs` (the Makefile's copy)."""
    wanted = (
        "a prefix is used once",
        "the run directories that hold a `verdict.json` are results",
        "`experiments/runs/<prefix>.unplaced-<i>of<n>.*`",
        "`experiments/runs/<prefix>.lock`",
        "ends with status 3",
        "both copies stay whole",
    )
    return all(each in text for each in wanted)


def test_the_versions_row_names_exactly_the_fields_the_code_writes() -> None:
    assert versions_fields(adr()) == [*IMAGE_FIELDS, *VERSION_FIELDS]


def test_the_image_fields_are_those_the_image_build_writes() -> None:
    source = (ROOT / "docker" / "versions.py").read_text(encoding="utf-8")
    assert tuple(re.findall(r'^        "([a-z_]+)": ', source, re.M)) == IMAGE_FIELDS


def test_the_adr_says_where_the_values_come_from_and_where_a_host_keeps_the_runs() -> None:
    assert names_the_sources_and_the_layout(adr())


def test_the_adr_says_what_a_copy_leaves_on_the_host() -> None:
    # A prefix is used once, only a run directory with its verdict is a result, the two sibling
    # names of a copy, and a name met under the prefix: status 3, both copies kept.
    text = adr()
    section = text.split("### 5. The run directory")[1].split("### 6. The verdict")[0]
    assert names_what_a_copy_leaves_on_the_host(section)


def test_the_pins_hold_whatever_the_state_of_the_amendment() -> None:
    # The fields and the layout are pinned, not the words of the `**Amended**:` line or its
    # state: the maintainer's acceptance edits that line, and must not turn this tier red.
    text = accepted(adr())
    assert PENDING not in text
    assert versions_fields(text) == [*IMAGE_FIELDS, *VERSION_FIELDS]
    assert names_the_sources_and_the_layout(text)
    assert names_what_a_copy_leaves_on_the_host(text)
    # Nor do they depend on the header lines at all.
    headers = ("**Date**:", "**Status**:", "**Amended**:", "**Amended by**:")
    without_headers = "\n".join(line for line in text.splitlines() if not line.startswith(headers))
    assert without_headers != text
    assert versions_fields(without_headers) == [*IMAGE_FIELDS, *VERSION_FIELDS]
    assert names_the_sources_and_the_layout(without_headers)
    assert names_what_a_copy_leaves_on_the_host(without_headers)


def test_this_module_keeps_no_dead_helper() -> None:
    # The amendments are accepted (PR #94) and the ADR holds no pending mark, so a helper that
    # strips one changes nothing: with it gone, "no test here reads them" (above) is what the
    # code does. Every helper and constant that stays is used (#97, AC4).
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    constants = {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert not {"PENDING", "accepted"} & (functions | constants)
    used = {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    helpers = {name for name in functions if not name.startswith("test_")} | constants
    assert helpers <= used
