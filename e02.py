"""Fixed E02 comparison. Binance USD-M, first quarter 2026 UTC."""

import json
from pathlib import Path

from e01 import digest, summary
from engine import SLIPPAGE, simulate
from market import SYMBOLS, validate
from vision import history

START = 1767225600000
END = 1775001600000


def run():
    data, rules, quality = {}, {}, {}
    for symbol in SYMBOLS:
        rules[symbol], bars = history(symbol, 2026, 3)
        validate(symbol, rules[symbol], bars, START, END)
        data[symbol] = bars
        quality[symbol] = {
            "bars": len(bars),
            "sha256": digest(bars),
            "funding": sum(b.funding is not None for b in bars),
        }
    journal_dir = Path("runs/e02/q1")
    journal_dir.mkdir(parents=True, exist_ok=True)
    results = {}
    for name in ("flat", "hold", "base", "cost_gate"):
        for stress in (1, 2) if name in ("base", "cost_gate") else (1,):
            events, metrics = simulate(data, rules, 200, name, stress * SLIPPAGE)
            key = f"{name}-{stress}x"
            results[key] = summary(events, metrics, 100)
            with (journal_dir / f"{key}.jsonl").open("w") as log:
                for event in events:
                    print(json.dumps(event), file=log)
    output = Path("reports/e02")
    output.mkdir(exist_ok=True, parents=True)
    (output / "q1.json").write_text(
        json.dumps(
            {"start": START, "end": END, "quality": quality, "results": results},
            indent=2,
        )
        + "\n"
    )
    for key, r in results.items():
        print(
            key,
            r["trades"],
            round(r["return_pct"], 2),
            round(r["max_dd"] * 100, 2),
            r["halted"],
        )


if __name__ == "__main__":
    run()
