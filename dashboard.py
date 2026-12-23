"""Generate a portable read-only report. Verify every journal before display."""

import gzip
import json
import math
from pathlib import Path

from audit import audit, daily_interval
from e01 import digest

REPORTS = Path("reports/2025")
FIELDS = (
    "bar_utc",
    "kind",
    "symbol",
    "reason",
    "net",
    "fill",
    "side",
    "qty",
    "fee",
    "amount",
    "risk",
    "drawdown",
)


def load_reports():
    protocol = json.loads((REPORTS / "protocol.json").read_text())
    with gzip.open(REPORTS / "events.json.gz", "rt") as source:
        journals = json.load(source)
    with gzip.open(REPORTS.parent / "events-2026.json.gz", "rt") as source:
        journals.update(json.load(source))
    periods = {}
    for period in ("development", "validation", "final"):
        report = json.loads((REPORTS / f"{period}.json").read_text())
        if report["protocol"] != digest(protocol):
            raise ValueError("Report/protocol mismatch")
        periods[period] = report
        report["quality"] = protocol["quality"]
    for period, filename in (
        ("e02", "q1"),
        ("e03", "q2"),
        ("e04", "q3"),
        ("e05", "control"),
    ):
        report = json.loads((REPORTS.parent / period / f"{filename}.json").read_text())
        report["end_exclusive"] = report.pop("end")
        periods[period] = report
    return protocol, periods, journals


def collect(source=None):
    protocol, periods, journals = load_reports() if source is None else source
    for period, report in periods.items():
        for key, metrics in report["results"].items():
            file = f"{period}-{key}"
            journal = journals[file]
            if digest(journal) != metrics["journal_sha256"]:
                raise ValueError(f"Corrupt journal {file}")
            total = sum(e["net"] for e in journal if e["kind"] == "exit")
            if not math.isclose(total, metrics["net"], abs_tol=1e-8):
                raise ValueError(f"Net reconciliation failed {file}")
            metrics["gross"] = audit(journal, metrics, 2 if key.endswith("2x") else 1)
            metrics["daily_interval"] = daily_interval(
                journal, report["start"], report["end_exclusive"]
            )
            metrics["events"] = [[e.get(k) for k in FIELDS] for e in journal]
    return {"periods": periods, "fx": protocol["fx"], "quality": protocol["quality"]}


def build(source=None):
    payload = collect(source)
    for name in ("outage", "rehearsal"):
        payload[name] = json.loads((REPORTS.parent / f"{name}.json").read_text())
    data = json.dumps(payload, separators=(",", ":"), allow_nan=False).replace(
        "<", r"\u003c"
    )
    html = Path("panel.html").read_text().replace("ATLAS_REPORT_DATA", data)
    Path("dist").mkdir(exist_ok=True)
    Path("dist/index.html").write_text(html)


if __name__ == "__main__":
    build()
