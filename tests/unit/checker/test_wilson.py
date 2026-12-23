"""The Wilson 95% interval of k successes in n runs (ticket 3.1, AC5; ADR 0008).

The reference bounds below were not produced by `wilson`. The Wilson interval is the set of
rates p the score test does not reject, n (k/n - p)^2 <= z^2 p (1 - p) with z = 1.96; each bound
is a root of that inequality's boundary, found by bisection in exact rational arithmetic
(Python's `fractions`), and rounded to 4 decimals. A bound at 0 (k = 0) or 1 (k = n) is exact.
"""

from __future__ import annotations

import pytest

from eoa.checker.stats import Z, wilson

REFERENCE = [
    # k, n, lower, upper
    (0, 30, 0.0000, 0.1135),
    (1, 30, 0.0059, 0.1667),
    (7, 30, 0.1179, 0.4093),
    (12, 30, 0.2459, 0.5768),
    (15, 30, 0.3315, 0.6685),
    (29, 30, 0.8333, 0.9941),
    (30, 30, 0.8865, 1.0000),
    (3, 10, 0.1078, 0.6032),
    (50, 100, 0.4038, 0.5962),
    (0, 1, 0.0000, 0.7935),
    (1, 1, 0.2065, 1.0000),
]


def test_the_interval_is_the_95_percent_one() -> None:
    assert Z == 1.96


@pytest.mark.parametrize(("k", "n", "lower", "upper"), REFERENCE)
def test_wilson_matches_the_reference_bounds_to_4_decimals(
    k: int, n: int, lower: float, upper: float
) -> None:
    low, high = wilson(k, n)
    assert f"{low:.4f}" == f"{lower:.4f}"
    assert f"{high:.4f}" == f"{upper:.4f}"


def test_zero_of_thirty_has_an_upper_bound_of_0_1135() -> None:
    # H2's figure (plan Section 3.2): no duplicate in 30 runs still allows a rate of about 11%.
    low, high = wilson(0, 30)
    assert low == 0.0
    assert round(high, 4) == 0.1135


def test_all_of_n_has_an_upper_bound_of_exactly_one() -> None:
    low, high = wilson(30, 30)
    assert high == 1.0
    assert round(low, 4) == 0.8865


@pytest.mark.parametrize("n", [1, 2, 3, 30, 100])
def test_the_bounds_contain_the_observed_rate_and_stay_in_the_unit_interval(n: int) -> None:
    for k in range(n + 1):
        low, high = wilson(k, n)
        assert 0.0 <= low <= k / n <= high <= 1.0


def test_the_interval_is_symmetric_in_successes_and_failures() -> None:
    for k in range(31):
        low, high = wilson(k, 30)
        mirrored_low, mirrored_high = wilson(30 - k, 30)
        assert low == pytest.approx(1 - mirrored_high, abs=1e-12)
        assert high == pytest.approx(1 - mirrored_low, abs=1e-12)


@pytest.mark.parametrize(("k", "n"), [(0, 0), (-1, 30), (31, 30), (1, -1)])
def test_wilson_refuses_counts_that_are_not_k_of_n_runs(k: int, n: int) -> None:
    with pytest.raises(ValueError, match="wilson"):
        wilson(k, n)


@pytest.mark.parametrize(("k", "n"), [(1.0, 30), (1, 30.0), (True, 30)])
def test_wilson_refuses_counts_that_are_not_integers(k: object, n: object) -> None:
    with pytest.raises(ValueError, match="wilson"):
        wilson(k, n)  # type: ignore[arg-type]  # an int is declared: the refusal is the test
