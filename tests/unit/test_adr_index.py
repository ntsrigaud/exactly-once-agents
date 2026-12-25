"""The ADR index says of each ADR what the ADR's own header says (ticket 4b-5.1, #152, AC5).

`docs/adr/README.md` has one row per ADR. Its status cell is derived here from the header of
the ADR, the lines above its first `## ` heading, so an amendment that is not carried to the
index fails:

- the status word of the `**Status**:` line (`Accepted`), alone when nothing else applies;
- then, in brackets and separated by `; `, in this order: what the status line says after its
  dash, in lower case and with each link reduced to its number (`amends 0005`); `amended by`
  with the numbers of the `**Amended by**:` line (`amended by 0009`); and `amended` with the
  date of the latest dated `**Amended**:` line (`amended 2026-12-24`).

So ADR 0003, which ADR 0009 amends and which has dated amendments of its own, reads
`Accepted (amended by 0009; amended 2026-12-24)`. The row's number, title, link and date are
the ADR's too.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ADR_DIR = Path(__file__).resolve().parents[2] / "docs" / "adr"
ADRS = sorted(ADR_DIR.glob("[0-9][0-9][0-9][0-9]-*.md"))
HEADER_LINE = re.compile(r"^\*\*([^*]+)\*\*: (.+)$")
LINK = re.compile(r"\[(\d{4})\]\(\./[^)]+\)")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
ROW = re.compile(r"^\| (\d{4}) \| \[([^\]]+)\]\(\./([^)]+)\) \| ([^|]+) \| ([^|]+) \|$")


def header(text: str) -> dict[str, list[str]]:
    """The `**Key**: value` lines above the first `## ` heading, in order, by key."""
    found: dict[str, list[str]] = {}
    for line in text.splitlines():
        if line.startswith("## "):
            break
        match = HEADER_LINE.match(line)
        if match:
            found.setdefault(match[1], []).append(match[2])
    return found


def numbers(text: str) -> str:
    """`text` with each link to an ADR reduced to that ADR's number."""
    return LINK.sub(r"\1", text)


def status_cell(text: str) -> str:
    """The status cell of the index row of the ADR whose file holds `text`."""
    lines = header(text)
    (status,) = lines["Status"]
    word, _, relation = numbers(status).partition(" — ")
    notes = []
    if relation:
        notes.append(relation[0].lower() + relation[1:])
    notes.extend(f"amended by {numbers(by)}" for by in lines.get("Amended by", []))
    dates = [amended.split(" ", 1)[0] for amended in lines.get("Amended", [])]
    undated = [date for date in dates if not DATE.fullmatch(date)]
    assert not undated, f"an **Amended**: line starts with its date: {undated}"
    if dates:
        notes.append(f"amended {max(dates)}")
    return f"{word} ({'; '.join(notes)})" if notes else word


def rows() -> dict[str, re.Match[str]]:
    """The rows of the index's table, by ADR number."""
    index = (ADR_DIR / "README.md").read_text(encoding="utf-8")
    table = [line for line in index.splitlines() if re.match(r"^\| \d", line)]
    matches = [ROW.match(line) for line in table]
    assert all(matches), [line for line, match in zip(table, matches, strict=True) if not match]
    found = {match[1]: match for match in matches if match}
    assert len(found) == len(table), "an ADR number has two rows"
    return found


ADR = """# 0042: A Decision

**Date**: 2026-12-01
**Status**: {status}
{more}
## Context

**Amended**: 2031-01-01 (a line below the header is no header line)
"""


@pytest.mark.parametrize(
    ("status", "more", "cell"),
    [
        ("Accepted", "", "Accepted"),
        ("Proposed", "", "Proposed"),
        ("Deprecated", "", "Deprecated"),
        ("Superseded by [0050](./0050-next.md)", "", "Superseded by 0050"),
        ("Accepted — Amends [0003](./0003-a.md)", "", "Accepted (amends 0003)"),
        (
            "Accepted — Supersedes [0003](./0003-a.md), [0004](./0004-b.md)",
            "",
            "Accepted (supersedes 0003, 0004)",
        ),
        ("Accepted", "**Amended by**: [0009](./0009-b.md)\n", "Accepted (amended by 0009)"),
        (
            "Accepted",
            "**Amended by**: [0009](./0009-b.md), [0012](./0012-c.md)\n",
            "Accepted (amended by 0009, 0012)",
        ),
        (
            "Accepted",
            "**Amended**: 2026-12-23 (ticket 1, #1): one\n**Amended**: 2026-12-25 (#2): two\n",
            "Accepted (amended 2026-12-25)",
        ),
        (
            "Accepted — Amends [0005](./0005-a.md)",
            "**Amended by**: [0009](./0009-b.md)\n**Amended**: 2026-12-24 (#3): three\n",
            "Accepted (amends 0005; amended by 0009; amended 2026-12-24)",
        ),
    ],
)
def test_the_status_cell_is_the_one_form_of_what_the_header_says(
    status: str, more: str, cell: str
) -> None:
    assert status_cell(ADR.format(status=status, more=more)) == cell


def test_an_amended_line_without_its_date_is_no_header_the_index_can_follow() -> None:
    with pytest.raises(AssertionError, match="starts with its date"):
        status_cell(ADR.format(status="Accepted", more="**Amended**: later (#4): four\n"))


def test_the_index_has_one_row_per_adr_in_order() -> None:
    assert ADRS, ADR_DIR
    assert list(rows()) == [path.name[:4] for path in ADRS]


@pytest.mark.parametrize("path", ADRS, ids=lambda path: path.name[:4])
def test_the_row_of_an_adr_is_what_its_header_says(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    number = path.name[:4]
    row = rows()[number]
    (date,) = header(text)["Date"]
    assert text.splitlines()[0] == f"# {number}: {row[2]}"
    assert row[3] == path.name
    assert row[4] == status_cell(text)
    assert row[5] == date
