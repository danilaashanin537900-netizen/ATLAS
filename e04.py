"""E04. Compare fixed holding horizons on Q3 2026."""

import json
from collections import Counter
from pathlib import Path

from e01 import digest, summary
from engine import SLIPPAGE, simulate
from market import STEP, SYMBOLS, validate
from vision import history

START = 1782864000000
END = 1790812800000


def run():
    data, rules, quality = {}, {}, {}
    for symbol in SYMBOLS:
        rules[symbol], bars = history(symbol, 2026, 9)
        rows = [b for b in bars if b.t >= START]
        validate(symbol, rules[symbol], rows, START, END)
        data[symbol] = rows
        quality[symbol] = {
            "bars": len(rows),
            "funding": sum(b.funding is not None for b in rows),
            "sha256": digest(rows),
        }
    logs = Path("runs/e04")
    logs.mkdir(parents=True, exist_ok=True)
    results = {}
    for name in ("flat", "hold", "4h", "12h"):
        for stress in (1, 2) if name in ("4h", "12h") else (1,):
            events, metrics = simulate(
                data,
                rules,
                200,
                name if name in ("flat", "hold") else "base",
                SLIPPAGE * stress,
                max_bars=48 if name == "12h" else 16,
            )
            key = f"{name}-{stress}x"
            stop = next(
                (e["bar_utc"] + STEP for e in events if e["kind"] == "halt"), END
            )
            costs = metrics["fees"] + metrics["execution_cost"]
            result = summary(events, metrics, 100)
            result.update(
                exits=Counter(e["reason"] for e in events if e["kind"] == "exit"),
                active_days=(stop - START) / 86400000,
                costs=costs,
                daily_cost=costs * 86400000 / (stop - START),
            )
            results[key] = result
            with (logs / f"{key}.jsonl").open("w") as out:
                for event in events:
                    print(json.dumps(event), file=out)
            print(
                key,
                result["trades"],
                *(
                    round(result[k], 3)
                    for k in (
                        "return_pct",
                        "max_dd",
                        "costs",
                        "daily_cost",
                        "active_days",
                    )
                ),
                result["halted"],
            )
    report = {"start": START, "end": END, "quality": quality, "results": results}
    Path("reports/e04/q3.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    run()
