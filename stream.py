"""Offline ATLAS feed replay with persistent per-contract checkpoints."""

import json
import math
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from e05 import hourly
from market import STEP, SYMBOLS, Bar
from vision import history

WINDOW = 196
MAX_DELAY = 60_000


class Feed:
    def __init__(self, db):
        self.db = db
        db.executescript("""
        CREATE TABLE IF NOT EXISTS checkpoints(
            symbol TEXT PRIMARY KEY, last INTEGER NOT NULL, bars TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS decisions(
            symbol TEXT, stamp INTEGER, received INTEGER, state TEXT, side INTEGER,
            PRIMARY KEY(symbol,stamp)
        );
        """)

    def push(self, symbol, bar, received):
        if symbol not in SYMBOLS or bar.t % STEP or received < bar.t + STEP:
            raise ValueError("Invalid symbol, bar grid or open candle")
        if not (
            all(math.isfinite(x) for x in bar[1:6])
            and bar.volume >= 0
            and 0
            < bar.low
            <= min(bar.open, bar.close)
            <= max(bar.open, bar.close)
            <= bar.high
        ):
            raise ValueError("Invalid OHLCV")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            record = self.db.execute(
                "SELECT last,bars FROM checkpoints WHERE symbol=?", (symbol,)
            ).fetchone()
            rows = []
            if record:
                last, raw = record
                if bar.t <= last:
                    return "duplicate_or_old"
                if bar.t == last + STEP:
                    rows = [Bar(*b) for b in json.loads(raw)]
            side = None
            if received - bar.t - STEP > MAX_DELAY:
                state = "stale"
                rows = []
            else:
                rows.append(bar)
                rows = rows[-WINDOW:]
                if record and bar.t != record[0] + STEP:
                    state = "gap"
                elif len(rows) < WINDOW:
                    state = "warmup"
                else:
                    setup = hourly(rows, "range")
                    state = "signal" if setup else "ready"
                    if setup:
                        side = setup[0]
            self.db.execute(
                "INSERT OR REPLACE INTO checkpoints VALUES(?,?,?)",
                (symbol, bar.t, json.dumps(rows, allow_nan=False)),
            )
            self.db.execute(
                "INSERT INTO decisions VALUES(?,?,?,?,?)",
                (symbol, bar.t, received, state, side),
            )
        return state


def replay():
    path = Path("data/replay.sqlite3")
    path.parent.mkdir(exist_ok=True, parents=True)
    counts = Counter()
    with closing(sqlite3.connect(path)) as db:
        feed = Feed(db)
        for symbol in SYMBOLS:
            _, rows = history(symbol, 2026, 11)
            for i, bar in enumerate(rows[-480:]):
                if i == 210:
                    continue
                received = bar.t + STEP + (120000 if i == 260 else 1000)
                counts[feed.push(symbol, bar, received)] += 1
                if i == 300:
                    counts[feed.push(symbol, bar, received)] += 1
        print(counts)
        print(
            db.execute("SELECT state,count(*) FROM decisions GROUP BY state").fetchall()
        )


if __name__ == "__main__":
    replay()
