"""E05: hourly trend pullbacks versus range reversals."""

import argparse
import json
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from statistics import median, pstdev

from e01 import digest, summary
from engine import SLIPPAGE, simulate
from market import STEP, SYMBOLS, validate
from vision import history

OUT = Path("reports/e05")


def hourly(rows, mode):
    if len(rows) < 196 or (rows[-1].t + STEP) % (4 * STEP):
        return None
    closes = [b.close for b in rows[3::4]]
    window = closes[-21:-1]
    fast = sum(window) / 20
    slow = sum(closes[:-1]) / 48
    prev, last = closes[-2:]
    if mode == "breakout48":
        previous_hours = rows[-196:-4]
        if last > max(b.high for b in previous_hours):
            side = 1
        elif last < min(b.low for b in previous_hours):
            side = -1
        else:
            return None
    elif mode == "pullback":
        if prev <= fast < last and fast > slow:
            side = 1
        elif prev >= fast > last and fast < slow:
            side = -1
        else:
            return None
    elif mode == "range":
        width = 2 * pstdev(window)
        if prev < fast - width and fast - width <= last <= fast:
            side = 1
        elif prev > fast + width and fast <= last <= fast + width:
            side = -1
        else:
            return None
    else:
        raise ValueError(mode)
    ranges = []
    for i in range(len(rows) - 56, len(rows), 4):
        hour = rows[i : i + 4]
        previous = rows[i - 1].close
        ranges.append(
            max(previous, *(b.high for b in hour))
            - min(previous, *(b.low for b in hour))
        )
    atr = sum(ranges) / 14
    if atr <= 0 or (mode == "range" and abs(fast - slow) >= atr):
        return None
    return side, 1.5 * atr


def timestamp(year, month):
    return int(
        datetime(
            year + int(month == 13), 1 if month == 13 else month, 1, tzinfo=UTC
        ).timestamp()
        * 1000
    )


def load_periods(year, last_month, first_month=1):
    raw, rules = {}, {}
    for s in SYMBOLS:
        rules[s], raw[s] = history(s, year, last_month)
    for m in range(first_month, last_month + 1, 3):
        start, end = timestamp(year, m), timestamp(year, min(m + 3, last_month + 1))
        data = {s: [b for b in rows if start <= b.t < end] for s, rows in raw.items()}
        for s in SYMBOLS:
            validate(s, rules[s], data[s], start, end)
        yield start, end, data, rules


def trial(data, rules, name, stress=1):
    custom = name in ("pullback", "range", "breakout48")
    events, metrics = simulate(
        data,
        rules,
        200,
        "base" if custom else name,
        stress * SLIPPAGE,
        max_bars=48 if custom else 16,
        entry_rule=partial(hourly, mode=name) if custom else None,
    )
    result = summary(events, metrics, 100)
    result["entry_symbols"] = sorted(
        {e["symbol"] for e in events if e["kind"] == "entry"}
    )
    result["costs"] = metrics["fees"] + metrics["execution_cost"]
    if (
        abs(sum(e["net"] for e in events if e["kind"] == "exit") - metrics["net"])
        > 1e-7
    ):
        raise ValueError("Cash mismatch")
    return result, events


def develop():
    quarters = {}
    for year, last in ((2025, 12), (2026, 9)):
        for start, end, data, rules in load_periods(year, last):
            quarters[str(start)] = {
                name: trial(data, rules, name)[0] for name in ("pullback", "range")
            }
    scores = {
        name: median(q[name]["return_pct"] for q in quarters.values())
        for name in ("pullback", "range")
    }
    print(scores)
    return {
        "selected": max(scores, key=scores.get),
        "median": scores,
        "quarters": quarters,
    }


def evaluate():
    selection = json.loads((OUT / "development.json").read_text())
    name = selection["selected"]
    start, end, data, rules = next(load_periods(2026, 11, 10))
    logs = Path("runs/e05")
    logs.mkdir(parents=True, exist_ok=True)
    results = {}
    for variant in ("flat", "hold", "base", name):
        for stress in (1, 2) if variant in ("base", name) else (1,):
            key = f"{variant}-{stress}x"
            r, events = trial(data, rules, variant, stress)
            results[key] = r
            (logs / f"{key}.jsonl").write_text(
                "".join(json.dumps(e) + "\n" for e in events)
            )
            print(
                key,
                r["trades"],
                round(r["return_pct"], 3),
                round(r["max_dd"] * 100, 3),
                r["halted"],
                r["entry_symbols"],
            )
    quality = {
        s: {
            "bars": len(rows),
            "funding": sum(b.funding is not None for b in rows),
            "sha256": digest(rows),
        }
        for s, rows in data.items()
    }
    return {
        "start": start,
        "end": end,
        "quality": quality,
        "results": results,
        "selection": digest(selection),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["development", "control"])
    stage = parser.parse_args().stage
    report = develop() if stage == "development" else evaluate()
    (OUT / f"{stage}.json").write_text(json.dumps(report, indent=2) + "\n")
