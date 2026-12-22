"""Reconcile a virtual account against archived simulation events after interruption."""

import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path

from e01 import digest
from engine import FEE


def apply_event(book, event):
    """Update a single simulation in journal order, including funding and fees."""
    if event["id"] != book["cursor"] + 1 or event["bar_utc"] < book["stamp"]:
        raise ValueError("Event gap or time reversal")
    positions = book["positions"]
    symbol = event["symbol"]
    kind = event["kind"]
    if kind == "entry":
        if book["halted"] or symbol in positions or len(positions) >= 2:
            raise ValueError("Blocked or duplicate entry")
        fee = abs(event["qty"]) * event["fill"] * FEE
        if not math.isclose(fee, event["fee"]):
            raise ValueError("Entry fee mismatch")
        positions[symbol] = {
            k: event[k]
            for k in ("qty", "fill", "bar_utc", "stop", "target", "risk", "fee")
        }
        positions[symbol]["funding"] = 0
        book["cash"] -= fee
    elif kind == "funding":
        positions[symbol]["funding"] += event["amount"]
        book["cash"] += event["amount"]
    elif kind == "exit":
        p = positions[symbol]
        fee = abs(p["qty"]) * event["fill"] * FEE
        gain = (event["fill"] - p["fill"]) * p["qty"] - fee
        if (
            p["bar_utc"] != event["opened"]
            or not math.isclose(fee, event["fee"])
            or not math.isclose(
                gain + p["funding"] - p["fee"], event["net"], abs_tol=1e-8
            )
        ):
            raise ValueError("Exit mismatch")
        book["cash"] += gain
        del positions[symbol]
    elif kind == "halt":
        book["halted"] = True
    elif kind not in ("warning", "reject"):
        raise ValueError("Unknown event")
    book.update(cursor=event["id"], stamp=event["bar_utc"])


def reconcile(db, trial, events, metrics, until=None):
    if digest(events) != metrics["journal_sha256"]:
        raise ValueError("Unexpected journal")
    db.execute("""CREATE TABLE IF NOT EXISTS books(
        trial TEXT PRIMARY KEY, source TEXT NOT NULL, state TEXT NOT NULL)""")
    with db:
        db.execute("BEGIN IMMEDIATE")
        stored = db.execute(
            "SELECT source,state FROM books WHERE trial=?", (trial,)
        ).fetchone()
        book = {
            "cursor": 0,
            "stamp": 0,
            "positions": {},
            "cash": 200.0,
            "halted": False,
        }
        cursor = 0
        if stored:
            source, raw = stored
            if source != metrics["journal_sha256"]:
                raise ValueError("Changed source")
            saved = json.loads(raw)
            cursor = saved["cursor"]
            for event in events[:cursor]:
                apply_event(book, event)
            if book != saved:
                raise ValueError("Checkpoint mismatch")
        end = len(events) if until is None else until
        if not cursor <= end <= len(events):
            raise ValueError("Invalid checkpoint range")
        for event in events[cursor:end]:
            apply_event(book, event)
        if end == len(events) and (
            book["positions"]
            or book["halted"] != metrics["halted"]
            or not math.isclose(book["cash"] - 200, metrics["net"], abs_tol=1e-8)
        ):
            raise ValueError("Final account mismatch")
        db.execute(
            "INSERT OR REPLACE INTO books VALUES(?,?,?)",
            (trial, metrics["journal_sha256"], json.dumps(book, allow_nan=False)),
        )
        return book


def exercise(path):
    from dashboard import load_reports

    _, periods, journals = load_reports()
    saved = 0
    restored = 0
    halted = 0
    for period, report in periods.items():
        for key, metrics in report["results"].items():
            trial = f"{period}-{key}"
            rows = journals[trial]
            cut = next((e["id"] for e in rows if e["kind"] == "entry"), 0)
            with closing(sqlite3.connect(path)) as db:
                if reconcile(db, trial, rows, metrics, cut)["positions"]:
                    saved += 1
            with closing(sqlite3.connect(path)) as db:
                final = reconcile(db, trial, rows, metrics)
                if reconcile(db, trial, rows, metrics) != final:
                    raise ValueError("Duplicate replay")
                halted += final["halted"]
                restored += 1
    print(
        f"Recovered {restored} accounts, {saved} interrupted with open positions, {halted} halted"
    )


if __name__ == "__main__":
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as folder:
        exercise(Path(folder) / "recovery.db")
