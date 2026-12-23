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


def adr() -> str:
    found = sorted((ROOT / "docs" / "adr").glob("0005-*.md"))
    assert len(found) == 1, found
    return found[0].read_text(encoding="utf-8")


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
    # state: an edit of that line must not turn this tier red. The pins do not depend on the
    # header lines at all.
    text = adr()
    headers = ("**Date**:", "**Status**:", "**Amended**:", "**Amended by**:")
    without_headers = "\n".join(line for line in text.splitlines() if not line.startswith(headers))
    assert without_headers != text
    assert versions_fields(without_headers) == [*IMAGE_FIELDS, *VERSION_FIELDS]
    assert names_the_sources_and_the_layout(without_headers)
    assert names_what_a_copy_leaves_on_the_host(without_headers)


def unused_helpers(source: str) -> set[str]:
    """The module-level helpers and constants of `source` that no test of it reaches.

    A helper is a function that is no test, or a constant. It is used when a statement that
    defines no helper (a test, most of all) loads its name, or when a used helper does: a load
    inside the helper's own definition, or inside another helper nothing reaches, is no use.
    """
    loads: dict[str, set[str]] = {}
    reached: set[str] = set()
    for node in ast.parse(source).body:
        names = {
            inner.id
            for inner in ast.walk(node)
            if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Load)
        }
        if isinstance(node, ast.FunctionDef) and not node.name.startswith("test_"):
            loads[node.name] = names
        elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
            loads.update({t.id: names for t in node.targets if isinstance(t, ast.Name)})
        else:
            reached |= names
    used: set[str] = set()
    while found := (reached & loads.keys()) - used:
        used |= found
        reached = reached.union(*(loads[name] for name in found))
    return loads.keys() - used


DEAD_CODE = """
USED = 1
ONLY_THE_DEAD = 2

def used():
    return USED

def alone():
    return alone() + ONLY_THE_DEAD

def ping():
    return pong()

def pong():
    return ping()

def never():
    return 0

def test_something():
    assert used()
"""


def test_a_helper_no_test_reaches_is_dead() -> None:
    # Used means reached from a test: a helper only itself calls, two that only call each
    # other and a constant only a dead helper reads are dead, like one nothing names.
    assert unused_helpers(DEAD_CODE) == {
        "ONLY_THE_DEAD",
        "alone",
        "ping",
        "pong",
        "never",
    }


def test_this_module_keeps_no_dead_helper() -> None:
    # The amendments are accepted (PR #94) and the ADR holds no pending mark, so a helper that
    # strips one changes nothing: with it gone, "no test here reads them" (above) is what the
    # code does. Every helper and constant that stays is used (#97, AC4).
    source = Path(__file__).read_text(encoding="utf-8")
    assert "\nPENDING = " not in source
    assert "\ndef accepted(" not in source
    assert unused_helpers(source) == set()
