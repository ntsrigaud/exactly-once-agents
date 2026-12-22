"""The statistics of a cell: the Wilson 95% interval of a rate (plan Section 4.5, ADR 0008).

A cell reports k runs with some outcome (a duplicate, a missing effect, a belief mismatch) out
of its n runs. `wilson(k, n)` gives the Wilson score interval of the underlying rate at 95%
confidence (z = 1.96): the rates p that the score test does not reject,
n (k/n - p)^2 <= z^2 p (1 - p). Unlike the normal approximation it stays inside [0, 1] and is
not empty at k = 0 or k = n, the outcomes the matrix expects most: 0 of 30 gives [0, 0.1135].
"""

from __future__ import annotations

import math

# The two-sided 95% quantile of the normal distribution, to the two decimals ADR 0008 fixes.
Z = 1.96


def _integer(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"wilson: {name} {value!r} must be an integer")


def wilson(k: int, n: int) -> tuple[float, float]:
    """The Wilson 95% bounds `(lower, upper)` of the rate behind `k` successes in `n` runs.

    The lower bound of 0 successes is exactly 0.0 and the upper bound of `n` successes exactly
    1.0. `n` must be at least 1 and `k` between 0 and `n`; anything else is a `ValueError`.
    """
    _integer("k", k)
    _integer("n", n)
    if n < 1 or not 0 <= k <= n:
        raise ValueError(f"wilson: {k} of {n} is not k successes in n runs, n at least 1")
    rate = k / n
    z2 = Z * Z
    denominator = 1 + z2 / n
    centre = (rate + z2 / (2 * n)) / denominator
    half = Z * math.sqrt(rate * (1 - rate) / n + z2 / (4 * n * n)) / denominator
    lower = 0.0 if k == 0 else max(centre - half, 0.0)
    upper = 1.0 if k == n else min(centre + half, 1.0)
    return lower, upper
