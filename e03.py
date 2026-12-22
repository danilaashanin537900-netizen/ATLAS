"""Fit on completed E01 trades, evaluate a frozen volatility/direction selector."""

import argparse
import gzip
import json
from bisect import bisect_right
from pathlib import Path
from statistics import mean, quantiles

from e01 import digest, summary
from engine import SLIPPAGE, simulate
from market import STEP, SYMBOLS, validate
from vision import history

OUT = Path("reports/e03")
START, END = 1775001600000, 1782864000000


def group(side, relative_stop, cuts):
    return f"{side}/{bisect_right(cuts, relative_stop)}"


def train():
    with gzip.open("reports/2025/events.json.gz", "rt") as source:
        journals = json.load(source)
    quotes = {}
    for symbol in SYMBOLS:
        rules, bars = history(symbol)
        validate(symbol, rules, bars)
        quotes[symbol] = {bar.t: bar.close for bar in bars}
    samples = []
    for period in ("development", "validation", "final"):
        events = journals[period + "-base-1x"]
        report = json.loads(Path(f"reports/2025/{period}.json").read_text())
        if digest(events) != report["results"]["base-1x"]["journal_sha256"]:
            raise ValueError("Training journal mismatch")
        positions = {}
        for e in events:
            symbol = e["symbol"]
            if e["kind"] == "entry":
                positions[symbol] = (
                    e["side"],
                    e["distance"] / quotes[symbol][e["bar_utc"] - STEP],
                    e["risk"],
                )
            elif e["kind"] == "exit":
                side, rel, risk = positions.pop(symbol)
                samples.append((side, rel, e["net"] / risk))
        if positions:
            raise ValueError("Incomplete training labels")
    cuts = quantiles([rel for _, rel, _ in samples], n=3, method="inclusive")
    prior = mean(y for _, _, y in samples)
    buckets = {}
    for side, rel, y in samples:
        buckets.setdefault(group(side, rel, cuts), []).append(y)
    scores = {k: (sum(ys) + 20 * prior) / (len(ys) + 20) for k, ys in buckets.items()}
    return {
        "cuts": cuts,
        "scores": scores,
        "counts": {k: len(v) for k, v in buckets.items()},
        "accepted": sorted(scores, key=lambda k: (-scores[k], k))[:2],
    }


def evaluate(model):
    data, rules = {}, {}
    for s in SYMBOLS:
        rules[s], rows = history(s, 2026, 6)
        data[s] = [b for b in rows if b.t >= START]
        validate(s, rules[s], data[s], START, END)

    def accept(side, relative_stop):
        return group(side, relative_stop, model["cuts"]) in model["accepted"]

    results = {}
    logs = Path("runs/e03")
    logs.mkdir(parents=True, exist_ok=True)
    for strategy in ("flat", "hold", "base", "model"):
        for stress in (1, 2) if strategy in ("base", "model") else (1,):
            events, metrics = simulate(
                data,
                rules,
                200,
                "base" if strategy == "model" else strategy,
                stress * SLIPPAGE,
                selector=accept if strategy == "model" else None,
            )
            key = f"{strategy}-{stress}x"
            results[key] = summary(events, metrics, 100)
            (logs / f"{key}.jsonl").write_text(
                "".join(json.dumps(e) + "\n" for e in events)
            )
    return {
        "model_sha256": digest(model),
        "start": START,
        "end": END,
        "quality": {
            s: {
                "bars": len(rows),
                "sha256": digest(rows),
                "funding": sum(b.funding is not None for b in rows),
            }
            for s, rows in data.items()
        },
        "results": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["train", "evaluate"])
    if parser.parse_args().command == "train":
        (OUT / "model.json").write_text(json.dumps(train(), indent=2) + "\n")
    else:
        report = evaluate(json.loads((OUT / "model.json").read_text()))
        (OUT / "q2.json").write_text(json.dumps(report, indent=2) + "\n")
        for key, r in report["results"].items():
            print(
                key,
                r["trades"],
                round(r["return_pct"], 2),
                round(r["max_dd"] * 100, 2),
                r["halted"],
            )
