"""Exploratory paired comparison on previously used E05 periods."""

import json
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

from audit import audit
from e01 import digest
from e05 import load_periods, trial

OUT = Path("reports/e06")
MODES = ("range", "breakout48")


def score(pairs):
    if len(pairs) != 7:
        raise ValueError("Expected seven full quarters")
    rows = [p["breakout48"] for p in pairs]
    wins = sum(p["breakout48"]["net"] > p["range"]["net"] for p in pairs)
    mid = median(row["return_pct"] for row in rows)
    net = sum(row["net"] for row in rows)
    halted = sum(row["halted"] for row in rows)
    return {
        "median_pct": mid,
        "total_net": net,
        "wins_vs_range": wins,
        "halts": halted,
        "passed": mid > 0 and net > 0 and wins >= 4 and not halted,
    }


def evaluate():
    quarters = {}
    reference = json.loads(Path("reports/e05/development.json").read_text())
    control = json.loads(Path("reports/e05/control.json").read_text())
    for year, last in ((2025, 12), (2026, 11)):
        for start, end, data, rules in load_periods(year, last):
            label = datetime.fromtimestamp(start / 1000, UTC).strftime("%Y-%m")
            period = {"start": start, "end": end, "data_sha256": digest(data)}
            for stress in (1, 2):
                key = f"{stress}x"
                pair = period[key] = {}
                for mode in MODES:
                    metrics, events = trial(data, rules, mode, stress)
                    metrics["gross"] = audit(events, metrics, stress)
                    pair[mode] = metrics
                if start == control["start"]:
                    old = control["results"][f"range-{key}"]
                elif stress == 1:
                    old = reference["quarters"][str(start)]["range"]
                else:
                    continue
                if old["journal_sha256"] != pair["range"]["journal_sha256"]:
                    raise ValueError(f"E05 replay mismatch {label} {key}")
            quarters[label] = period
    diagnostic = quarters.pop("2026-10")
    scores = {k: score([q[k] for q in quarters.values()]) for k in ("1x", "2x")}
    return {
        "scores": scores,
        "passed": all(s["passed"] for s in scores.values()),
        "quarters": quarters,
        "diagnostic": diagnostic,
    }


def markdown(report):
    lines = [
        "# E06 · пробой диапазона за 48 часов",
        "",
        "Критерии выполнены." if report["passed"] else "Критерии не выполнены.",
        "Повторный анализ ранее использованных данных. Каждый квартал начинается с 200 USDT.",
        "Сравниваем с возвратом в диапазон E05. В сценарии 2× удвоено только скольжение.",
        "",
        "| Период | E05 1× | E06 1× | E05 2× | E06 2× |",
        "|---|---:|---:|---:|---:|",
    ]
    periods = report["quarters"]
    for start, period in list(periods.items()) + [
        ("Окт–ноя 2026¹", report["diagnostic"])
    ]:
        label = (
            f"{start[:4]} Q{int(start[-2:]) // 3 + 1}" if start in periods else start
        )
        returns = [period[k][m]["return_pct"] for k in ("1x", "2x") for m in MODES]
        lines.append(f"| {label} | " + " | ".join(f"{r:+.2f}%" for r in returns) + " |")
    lines.extend(
        [
            "",
            "¹ Последние два месяца показаны отдельно и исключены из итогов ниже.",
            "",
            "## Суммы за семь отдельных квартальных запусков, USDT",
            "",
            "| Вариант | Сделок | До затрат | Комиссии | Спред и скольжение | Финансирование | Итог |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for key in ("1x", "2x"):
        for name, mode in zip(("E05", "E06"), MODES):
            rows = [p[key][mode] for p in periods.values()]
            count = sum(r["trades"] for r in rows)
            amounts = [
                sum(r[f] for r in rows)
                for f in ("gross", "fees", "execution_cost", "funding", "net")
            ]
            lines.append(
                f"| {name} {key} | {count} | "
                + " | ".join(f"{v:.2f}" for v in amounts)
                + " |"
            )
    lines.extend(
        [
            "",
            "Комиссии и стоимость исполнения вычитаются, финансирование учитывается со знаком. Суммы округлены независимо.",
            "Доход до затрат восстановлен по тем же сделкам. При смене скольжения меняются размеры позиций и состав сделок.",
            "",
            "[Протокол](protocol.md) · [Подробные результаты](comparison.json)",
        ]
    )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    report = evaluate()
    (OUT / "comparison.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n"
    )
    (OUT / "README.md").write_text(markdown(report))
    print(report["scores"])
