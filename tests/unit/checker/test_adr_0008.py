"""ADR 0008 records the statistics rules the checker implements (ticket 3.1, AC9).

The ADR and the code state the same rules: the tests below read the values from the code and
look for them in the ADR, so the two cannot drift apart unseen.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from eoa.checker.__main__ import EXIT_DIFFERENT, EXIT_INTERNAL, EXIT_REFUSED
from eoa.checker.aggregate import COLUMNS
from eoa.checker.compare import AXES, COUNT_COLUMNS
from eoa.checker.stats import Z, wilson
from eoa.checker.verdict import WORKLOADS

ADR_DIR = Path(__file__).resolve().parents[3] / "docs" / "adr"


def adr_0008() -> str:
    found = sorted(ADR_DIR.glob("0008-*.md"))
    assert len(found) == 1, found
    return found[0].read_text(encoding="utf-8")


def test_adr_0008_is_accepted_and_indexed() -> None:
    # The maintainer accepted the ADR on 2026-12-23; the index row follows the ADR's own status.
    text = adr_0008()
    assert text.startswith("# 0008: ")
    assert "\n**Status**: Accepted\n" in text
    index = (ADR_DIR / "README.md").read_text(encoding="utf-8")
    row = next(line for line in index.splitlines() if line.startswith("| 0008 | ["))
    # The row's one form (`tests/unit/test_adr_index.py`, which derives the whole cell from
    # the header): this ADR has dated amendments, and the latest one closes the cell.
    assert "| Accepted (amended 20" in row
    assert f"(./{sorted(ADR_DIR.glob('0008-*.md'))[0].name})" in row


@pytest.mark.parametrize(
    "rule",
    [
        # The sample size and the interval, with its reason.
        "30 runs per cell",
        "Wilson 95% interval",
        f"z = {Z}",
        f"{wilson(0, 30)[1]:.4f}",
        "normal approximation",
        # The headline metric.
        "duplicate-run rate is the headline metric",
        # The definitions.
        "beyond the expected count",
        "expected effects with no row",
        "`belief_mismatch` is true when",
        "`eoa.workloads.w1.EXPECTED_EFFECTS`",
        # A row of an unexpected tool (the maintainer's decision of 2026-12-22).
        "a duplicate only, never a belief mismatch",
        "decided by the maintainer on 2026-12-22",
        # Input the checker refuses: status 2, never 1, and what a number looks like.
        "exit status 2",
        "never 1",
        "names the file",
        "a positive decimal integer",
        "an event of another run",
        "the name of its run directory",
        "a run id seen twice",
        # The run count is reported, not required.
        "the run count it finds",
        # A failed run.
        "`run_failed`",
        "never dropped",
        # The cross-architecture rule.
        "deterministic",
        "every differing cell is listed and explained",
    ],
)
def test_adr_0008_states_each_rule(rule: str) -> None:
    assert rule in adr_0008()


def test_adr_0008_carries_the_amendment_of_ticket_97_in_its_header() -> None:
    # As ADR 0005's amendments: one `**Amended**:` header line under the status, which stays
    # as it is, and a dated paragraph that names the ticket.
    lines = adr_0008().splitlines()
    status = lines.index("**Status**: Accepted")
    assert lines[status + 1].startswith("**Amended**: 2026-12-23 (ticket 4a.3, #97): ")
    assert "(amended 2026-12-23, ticket 4a.3, #97)" in adr_0008()


@pytest.mark.parametrize(
    "statement",
    [
        # The third status, with its number read from the code, and the two it leaves alone.
        f"exit status {EXIT_INTERNAL} and the traceback on stderr for an error of the checker",
        f"Status {EXIT_REFUSED} is unchanged, for input that cannot be read or judged",
        f"so is status {EXIT_DIFFERENT}, `compare`'s",
        # The values newly refused (AC1, AC2 and AC6 of #97); the cell's columns from the code.
        "an effect id under 1",
        f"a cell whose {', '.join(list(AXES)[:-1])} or {list(AXES)[-1]} is not a value of the",
        "nested too deeply to read",
    ],
)
def test_adr_0008_states_the_amendment_of_ticket_97(statement: str) -> None:
    text = adr_0008()
    amendment = next(
        line for line in text.splitlines() if "(amended 2026-12-23, ticket 4a.3, #97)" in line
    )
    assert statement in amendment


def test_adr_0008_names_every_column_of_the_aggregate() -> None:
    text = adr_0008()
    absent = [name for name in (*COLUMNS, *COUNT_COLUMNS) if f"`{name}`" not in text]
    assert not absent, absent


def test_adr_0008_names_the_state_keys_the_checker_reads() -> None:
    text = adr_0008()
    for tool, key in WORKLOADS["w1"].state_ids.items():
        assert f"`{key}` for `{tool}`" in text
    assert "`done`" in text
    assert "`state.json`" in text
