"""ADR 0008 records the statistics rules the checker implements (ticket 3.1, AC9).

The ADR and the code state the same rules: the tests below read the values from the code and
look for them in the ADR, so the two cannot drift apart unseen.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from eoa.checker.aggregate import COLUMNS
from eoa.checker.compare import COUNT_COLUMNS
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
    assert "| Accepted |" in row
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
