"""Judge calibration against human labels (design T-3.2).

Agreement is Gwet's AC1 for two raters and a binary verdict: AC1 = (pa - pe) / (1 - pe), with pa
the observed agreement, q the mean of the two raters' positive rates and pe = 2q(1 - q). Unlike
Cohen's kappa it stays stable when nearly every item has the same verdict.
"""

from __future__ import annotations

from collections.abc import Sequence


def gwet_ac1(pairs: Sequence[tuple[bool, bool]]) -> float | None:
    """AC1 of two raters over items each rated by both; None when there are no items."""
    n = len(pairs)
    if n == 0:
        return None
    agreement = sum(a == b for a, b in pairs) / n
    q = sum(int(a) + int(b) for a, b in pairs) / (2 * n)
    chance = 2 * q * (1 - q)
    return (agreement - chance) / (1 - chance)
