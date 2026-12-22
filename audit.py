"""Reconcile fills against the published model and estimate sampling variation."""

from math import isclose
from random import Random

from engine import FEE, HALF_SPREAD, SLIPPAGE

DAY = 86400000


def audit(events, metrics, multiplier):
    positions = {}
    friction = fees = funding = gross = 0.0
    spread = HALF_SPREAD + multiplier * SLIPPAGE
    for event in events:
        kind = event["kind"]
        symbol = event["symbol"]
        if kind == "funding":
            if symbol not in positions:
                raise ValueError("Funding without position")
            funding += event["amount"]
        if kind == "entry":
            if symbol in positions:
                raise ValueError("Duplicate position")
            qty = event["qty"]
            quote = event["quote"]
            positions[symbol] = (qty, quote)
            if not isclose(event["fill"], quote * (1 + event["side"] * spread)):
                raise ValueError("Entry fill mismatch")
        elif kind == "exit":
            qty, entry = positions.pop(symbol)
            quote = event["fill"] / (1 - spread if qty > 0 else 1 + spread)
            gross += (quote - entry) * qty
        else:
            continue
        fees += abs(qty) * event["fill"] * FEE
        friction += abs(qty) * quote * spread
    if positions:
        raise ValueError("Unclosed positions")
    checks = {
        "execution_cost": friction,
        "fees": fees,
        "funding": funding,
        "net": gross - fees - friction + funding,
    }
    for key, value in checks.items():
        if not isclose(value, metrics[key], abs_tol=1e-8):
            raise ValueError(f"{key} mismatch")
    return gross


def daily_interval(events, start, end):
    """Circular seven-day block bootstrap of realized USDT per active calendar day."""
    cutoff = next((e["bar_utc"] + 1 for e in events if e["kind"] == "halt"), end)
    first = start // DAY
    values = [0.0] * ((cutoff - 1) // DAY - first + 1)
    for event in events:
        if event["kind"] == "exit":
            values[event["bar_utc"] // DAY - first] += event["net"]
    n = len(values)
    if n < 28 or not any(values):
        return None
    rng = Random(2026)
    samples = []
    doubled = values + values
    for _ in range(2000):
        total = 0
        for offset in range(0, n, 7):
            i = rng.randrange(n)
            total += sum(doubled[i : i + min(7, n - offset)])
        samples.append(total / n)
    samples.sort()
    return [samples[50], samples[1949]]
