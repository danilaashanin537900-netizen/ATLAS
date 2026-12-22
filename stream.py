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
        CREATE TABLE IF NOT EXISTS outages(
            symbol TEXT, missed INTEGER, detected INTEGER,
            PRIMARY KEY(symbol,missed)
        );
        CREATE TABLE IF NOT EXISTS feed_controls(
            id INTEGER PRIMARY KEY, changed TEXT DEFAULT CURRENT_TIMESTAMP,
            paused INTEGER NOT NULL CHECK(paused IN (0,1))
        );
        """)

    def paused(self):
        row = self.db.execute(
            "SELECT paused FROM feed_controls ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return bool(row and row[0])

    def set_paused(self, paused):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.paused() != paused:
                self.db.execute(
                    "INSERT INTO feed_controls(paused) VALUES(?)", (int(paused),)
                )
                self.db.execute("UPDATE checkpoints SET bars='[]'")

    def tick(self, now):
        """Call independently of incoming messages. A missing close invalidates the rolling window."""
        if type(now) is not int:
            raise ValueError("Expected UTC milliseconds")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            states = dict.fromkeys(SYMBOLS, "waiting")
            records = self.db.execute("""
                SELECT c.symbol,c.last,d.state,d.received,c.bars='[]'
                FROM checkpoints c JOIN decisions d
                ON c.symbol=d.symbol AND c.last=d.stamp
            """).fetchall()
            for symbol, last, state, received, empty in records:
                if now < received:
                    states[symbol] = "clock_error"
                elif now > last + 2 * STEP + MAX_DELAY:
                    states[symbol] = "offline"
                    added = self.db.execute(
                        "INSERT OR IGNORE INTO outages VALUES(?,?,?)",
                        (symbol, last + STEP, now),
                    )
                    if added.rowcount:
                        self.db.execute(
                            "UPDATE checkpoints SET bars='[]' WHERE symbol=?", (symbol,)
                        )
                elif self.db.execute(
                    "SELECT 1 FROM outages WHERE symbol=? AND missed=?",
                    (symbol, last + STEP),
                ).fetchone():
                    states[symbol] = "offline"
                else:
                    states[symbol] = (
                        "warmup"
                        if empty and state in ("ready", "signal", "paused")
                        else state
                    )
            if self.paused():
                return dict.fromkeys(SYMBOLS, "paused")
            return states

    def watch(self, interval=1.0):
        """Poll the persisted feed even if the producer stops completely."""
        import time

        previous = None
        while True:
            states = self.tick(time.time_ns() // 1_000_000)
            if states != previous:
                print(json.dumps(states), flush=True)
                previous = states
            time.sleep(interval)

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
            if self.paused():
                state = "paused"
                rows = []
            elif received - bar.t - STEP > MAX_DELAY:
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
    import argparse

    parser = argparse.ArgumentParser()
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--watch", type=Path, help="Observe an existing SQLite feed")
    actions.add_argument("--pause", type=Path, help="Block all new feed signals")
    actions.add_argument("--resume", type=Path, help="Start fresh warmup after a pause")
    args = parser.parse_args()
    path = args.watch or args.pause or args.resume
    if path:
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)
        ) as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='checkpoints'"
            ).fetchone():
                parser.error("Expected an existing ATLAS feed database")
            feed = Feed(db)
            if args.watch:
                feed.watch()
            else:
                feed.set_paused(args.pause is not None)
                print("paused" if feed.paused() else "enabled")
    else:
        replay()
