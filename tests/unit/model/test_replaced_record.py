"""What ADR 0012 says of its own sections that the shop replaced (ticket 5d.5, #211, AC2).

ADR 0013, Table 13, lists the parts of ADR 0012 that it replaces. They stay in ADR 0012 as they
were, since the recorded evaluations rest on them, and its last section says that they no longer
hold and which commit was the last with the code they describe.
"""

from __future__ import annotations

import re
from pathlib import Path

RECORDS = Path(__file__).resolve().parents[3] / "docs" / "adr"
LAST_COMMIT = "907c7cf3ef3a4669ea295bbb0e3918e0710243fa"
ROW = re.compile(r"^\| ([^|]+) \| [^|]+ \| [^|]+ \| [^|]+ \|$", re.M)


def text_of(number: str) -> str:
    (path,) = RECORDS.glob(f"{number}-*.md")
    return path.read_text(encoding="utf-8")


def sections(cells: list[str]) -> set[str]:
    """The numbers of the sections that the first cells of a table name."""
    return {number for cell in cells for number in re.findall(r"^\d+|(?<=and )\d+", cell)}


def test_the_amendment_names_every_section_the_shop_replaced_and_the_last_commit() -> None:
    record = text_of("0012")
    (header,) = re.findall(
        r"^\*\*Amended\*\*: 2026-12-28 \(ticket 5d\.5, #211\): .+$", record, re.M
    )
    assert "Section 12" in header
    amendment = record.partition("\n### 12. ")[2].partition("\n## ")[0]
    assert "ADR 0013" in amendment and f"`{LAST_COMMIT}`" in amendment

    replaced = text_of("0013").partition("\n**Table 13, ")[2].partition("\n### ")[0]
    named = sections(ROW.findall(replaced))
    assert named == {"2", "3", "4", "5", "6", "9", "10", "11"}
    assert sections(ROW.findall(amendment)) == named
    # Whoever opens one of them is sent to the amendment.
    for number in named:
        section = record.partition(f"\n### {number}. ")[2].partition("\n### ")[0]
        assert "amended 2026-12-28, Section 12" in section, number
