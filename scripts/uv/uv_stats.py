"""Small statistics helpers used by every UV measurement.

Only the summary/parse layer is unit-tested (``tests/uv_kit_test.py``): the
numbers themselves come from the target revisions, so the testable contract is
"given these samples, the table says this".
"""
from __future__ import annotations

import math
import statistics
from typing import Iterable, Sequence


def clean(values: Iterable[float | int | None]) -> list[float]:
    return [float(value) for value in values if value is not None]


def distribution(values: Sequence[float | int | None]) -> dict:
    """min / Q1 / median / Q3 / max / mean / n, with ``None`` for an empty set."""
    data = sorted(clean(values))
    if not data:
        return {"n": 0, "min": None, "q1": None, "median": None,
                "q3": None, "max": None, "mean": None}
    return {
        "n": len(data),
        "min": round(data[0], 3),
        "q1": round(_quantile(data, 0.25), 3),
        "median": round(statistics.median(data), 3),
        "q3": round(_quantile(data, 0.75), 3),
        "max": round(data[-1], 3),
        "mean": round(statistics.fmean(data), 3),
    }


def _quantile(sorted_data: Sequence[float], fraction: float) -> float:
    """Linear-interpolation quantile (the convention the 0.8.3 table used)."""
    if not sorted_data:
        return 0.0
    if len(sorted_data) == 1:
        return sorted_data[0]
    position = (len(sorted_data) - 1) * fraction
    lower = int(math.floor(position))
    upper = min(lower + 1, len(sorted_data) - 1)
    weight = position - lower
    return sorted_data[lower] * (1.0 - weight) + sorted_data[upper] * weight


def _normal_cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def mann_whitney(a: Sequence[float | int | None],
                 b: Sequence[float | int | None]) -> dict:
    """Two-sided Mann-Whitney U with a normal approximation and tie correction.

    This is the same judgement the 0.8.3 performance table used ("distribution
    overlap, z≈…"), so a UV1 row can be read next to that table.
    """
    left = clean(a)
    right = clean(b)
    if not left or not right:
        return {"u": None, "z": None, "p": None, "n1": len(left), "n2": len(right)}
    combined = [(value, 0) for value in left] + [(value, 1) for value in right]
    combined.sort(key=lambda item: item[0])
    ranks = [0.0] * len(combined)
    index = 0
    tie_sizes: list[int] = []
    while index < len(combined):
        end = index + 1
        while end < len(combined) and combined[end][0] == combined[index][0]:
            end += 1
        average_rank = (index + 1 + end) / 2.0
        for position in range(index, end):
            ranks[position] = average_rank
        tie_sizes.append(end - index)
        index = end
    rank_sum = sum(rank for rank, (_, group) in zip(ranks, combined) if group == 0)
    n1, n2 = len(left), len(right)
    u1 = rank_sum - n1 * (n1 + 1) / 2.0
    u2 = n1 * n2 - u1
    u = min(u1, u2)
    total = n1 + n2
    tie_term = sum(size ** 3 - size for size in tie_sizes)
    variance = (n1 * n2 / 12.0) * ((total + 1) - tie_term / (total * (total - 1)))
    if variance <= 0:
        return {"u": round(u, 3), "z": None, "p": None, "n1": n1, "n2": n2}
    z = (u - n1 * n2 / 2.0) / math.sqrt(variance)
    p = 2.0 * (1.0 - _normal_cdf(abs(z)))
    return {"u": round(u, 3), "z": round(z, 3), "p": round(p, 4),
            "n1": n1, "n2": n2}


def ols_slope(xs: Sequence[float], ys: Sequence[float]) -> dict:
    """Ordinary least squares ``y = a + b·x`` with R²."""
    if len(xs) != len(ys) or len(xs) < 2:
        return {"slope": None, "intercept": None, "r2": None, "n": len(xs)}
    mean_x = statistics.fmean(xs)
    mean_y = statistics.fmean(ys)
    sxx = sum((x - mean_x) ** 2 for x in xs)
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    if sxx == 0:
        return {"slope": None, "intercept": None, "r2": None, "n": len(xs)}
    slope = sxy / sxx
    intercept = mean_y - slope * mean_x
    ss_tot = sum((y - mean_y) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    r2 = None if ss_tot == 0 else 1.0 - ss_res / ss_tot
    return {"slope": slope, "intercept": intercept, "r2": r2, "n": len(xs)}


def window_slope(values: Sequence[float | int | None], sample_seconds: float,
                 window_seconds: float) -> dict:
    """Slope over the last *window_seconds* of an evenly sampled series.

    S4 samples RSS every ``sample_seconds``; the last window is the tail the
    plan judges ("后 2 小时斜率 ≈ 0"), not the whole run where startup
    allocation would dominate.
    """
    data = clean(values)
    if not data or sample_seconds <= 0:
        return {"slope_mb_per_s": None, "slope_mb_per_hour": None,
                "samples": 0, "window_seconds": window_seconds}
    count = max(2, int(round(window_seconds / sample_seconds)))
    tail = data[-count:]
    xs = [index * sample_seconds for index in range(len(tail))]
    fit = ols_slope(xs, tail)
    slope = fit["slope"]
    return {
        "slope_mb_per_s": None if slope is None else round(slope, 8),
        "slope_mb_per_hour": None if slope is None else round(slope * 3600.0, 3),
        "samples": len(tail),
        "window_seconds": window_seconds,
        "r2": None if fit["r2"] is None else round(fit["r2"], 4),
    }


def mb_per_round(values: Sequence[float | int | None], rounds: int) -> dict:
    """RSS growth per completed round (first vs last tenth, robust to one spike)."""
    data = clean(values)
    if len(data) < 2 or rounds <= 0:
        return {"mb_per_round": None, "first_mb": None, "last_mb": None}
    window = max(1, len(data) // 10)
    first = statistics.median(data[:window])
    last = statistics.median(data[-window:])
    return {
        "mb_per_round": round((last - first) / rounds, 4),
        "first_mb": round(first, 2),
        "last_mb": round(last, 2),
    }


def improvement(base: float | None, head: float | None,
                *, lower_is_better: bool = True) -> dict:
    """Absolute and relative change from *base* to *head*.

    ``pct`` is positive when the head is better, so a −14% latency and a +27%
    memory saving both read as positive improvements.
    """
    if base is None or head is None or base == 0:
        return {"delta": None, "pct": None, "better": None}
    delta = head - base
    raw_pct = delta / base * 100.0
    better_pct = -raw_pct if lower_is_better else raw_pct
    return {"delta": round(delta, 3), "pct": round(better_pct, 2),
            "better": better_pct > 0}


def verdict(base_values: Sequence[float | int | None],
            head_values: Sequence[float | int | None],
            *, lower_is_better: bool = True,
            improvement_pct: float | None = None,
            regression_floor: float | None = None) -> dict:
    """Compare two samples with the 0.8.3 table's rule.

    * ``improvement_pct``: the plan's threshold (UV1 asks for ≥30% faster);
      meeting it needs the medians, not one lucky round.
    * ``regression_floor``: a regression is only real when the median is worse
      by at least this absolute amount *and* the minimum is worse too (A-47).
    """
    base = distribution(base_values)
    head = distribution(head_values)
    change = improvement(base["median"], head["median"],
                         lower_is_better=lower_is_better)
    test = mann_whitney(base_values, head_values)
    label = "flat"
    if change["better"] is True:
        if improvement_pct is None or (change["pct"] or 0) >= improvement_pct:
            label = "improved"
    elif change["better"] is False:
        floor = regression_floor or 0.0
        minimum_worse = (
            base["min"] is not None and head["min"] is not None
            and ((head["min"] > base["min"]) if lower_is_better
                 else (head["min"] < base["min"]))
        )
        if abs(change["delta"] or 0) >= floor and minimum_worse:
            label = "regressed"
    return {"base": base, "head": head, "change": change,
            "mann_whitney": test, "verdict": label}
