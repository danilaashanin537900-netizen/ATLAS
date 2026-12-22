import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from zipfile import BadZipFile

from archive import read_asset
from engine import SLIPPAGE, simulate
from market import STEP, SYMBOLS, download, synthetic, validate
from vision import history

TRIALS = [
    ("flat", 1),
    ("hold", 1),
    ("base", 1),
    ("volume", 1),
    ("base", 2),
    ("volume", 2),
    *(
        (name, multiplier)
        for name in ("trend", "funding", "volatility")
        for multiplier in (1, 2)
    ),
]


def digest(obj):
    return hashlib.sha256(json.dumps(obj, allow_nan=False).encode()).hexdigest()


def summary(events, metrics, fx):
    trades = [e for e in events if e["kind"] == "exit"]
    pnl = [e["net"] for e in trades]
    losses = -sum(x for x in pnl if x < 0)
    by_month = {}
    for e in trades:
        month = datetime.fromtimestamp(e["bar_utc"] / 1000, UTC).strftime("%Y-%m")
        by_month[month] = by_month.get(month, 0) + e["net"]
    return dict(
        **metrics,
        trades=len(pnl),
        rejected=sum(e["kind"] == "reject" for e in events),
        rub=metrics["net"] * fx,
        return_pct=metrics["net"] * fx / 200,
        mean_trade=mean(pnl) if pnl else None,
        worst=min(pnl, default=None),
        profit_factor=sum(x for x in pnl if x > 0) / losses if losses else None,
        asset={s: sum(e["net"] for e in trades if e["symbol"] == s) for s in SYMBOLS},
        month=by_month,
        journal_sha256=digest(events),
    )


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", choices=["synthetic", "bybit", "binance"])
    parser.add_argument("--rub-per-usdt", type=float, required=True)
    parser.add_argument(
        "--final", action="store_true", help="Consume reserved 20 percent once"
    )
    parser.add_argument(
        "--archive", type=Path, help="Local Bybit E01 ZIP, offline only"
    )
    args = parser.parse_args()
    if args.archive and args.source != "bybit":
        parser.error("--archive requires the bybit source")
    fx = args.rub_per_usdt
    if not 0 < fx < float("inf"):
        parser.error("Expected positive finite exchange rate")
    root = Path("runs") / args.source
    root.mkdir(exist_ok=True, parents=True)
    rules, data, quality = {}, {}, {}
    for s in SYMBOLS:
        try:
            if args.archive:
                rules[s], rows = read_asset(args.archive, s)
            elif args.source == "binance":
                rules[s], rows = history(s)
            else:
                rules[s], rows = (download if args.source == "bybit" else synthetic)(s)
            validate(s, rules[s], rows)
        except (
            BadZipFile,
            OverflowError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
        ) as exc:
            failure = {
                "utc": datetime.now(UTC).isoformat(),
                "symbol": s,
                "error": str(exc),
                "passed": quality,
            }
            with (root / "failures.jsonl").open("a") as out:
                print(json.dumps(failure), file=out)
            parser.error(f"{s}: {exc}")
        data[s] = rows
        quality[s] = {
            "bars": len(rows),
            "funding": sum(b.funding is not None for b in rows),
            "sha256": digest(rows),
            "rules": rules[s],
            "gaps": 0,
            "duplicates": 0,
        }
    n = len(rows)
    protocol = {
        "source": args.source,
        "quality": quality,
        "fx": fx,
        "primary": "base",
        "trials": TRIALS,
        "version": "E01.2",
        "code": {
            f: hashlib.sha256(Path(__file__).with_name(f).read_bytes()).hexdigest()
            for f in ("market.py", "engine.py", "e01.py", "archive.py", "vision.py")
        },
    }
    signature = digest(protocol)
    dest = root / signature
    dest.mkdir(exist_ok=True)
    plan = dest / "protocol.json"
    splits = [("development", 0, n * 3 // 5), ("validation", n * 3 // 5, n * 4 // 5)]
    if args.final:
        if not (dest / "validation.json").exists() or not plan.exists():
            parser.error("Run development and validation with identical inputs first")
        with (root / "2025-final.lock").open("x") as lock:
            lock.write(signature)
        splits = [("final", n * 4 // 5, n)]
    else:
        plan.write_text(json.dumps(protocol, indent=2))
    print(args.source, dest)
    for name, start, end in splits:
        subset = {s: rows[start:end] for s, rows in data.items()}
        results = {}
        for variant, multiplier in TRIALS:
            key = f"{variant}-{multiplier}x"
            events, metrics = simulate(
                subset, rules, 20000 / fx, variant, SLIPPAGE * multiplier
            )
            results[key] = summary(events, metrics, fx)
            with (dest / f"{name}-{key}.jsonl").open("w") as out:
                for event in events:
                    print(json.dumps(event), file=out)
            print(
                name,
                key,
                results[key]["trades"],
                round(results[key]["return_pct"], 3),
                round(metrics["max_dd"] * 100, 3),
                round(metrics["mean_exposure"], 3),
            )
        # Ex-post exposure comparison only. Never feed into position sizing.
        held = results["hold-1x"]
        for result in results.values():
            if held["mean_exposure"]:
                equivalent = (
                    held["net"] * result["mean_exposure"] / held["mean_exposure"]
                )
                result["hold_scaled_usdt"] = equivalent
                result["vs_scaled_hold_usdt"] = result["net"] - equivalent
        report = {
            "source": args.source,
            "protocol": signature,
            "start": rows[start].t,
            "end_exclusive": rows[end - 1].t + STEP,
            "results": results,
            "conclusion": "Преимущество не подтверждено",
        }
        (dest / f"{name}.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False)
        )


if __name__ == "__main__":
    run()
