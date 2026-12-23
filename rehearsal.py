"""Offline, deterministic feed-to-execution rehearsal on a fixed market archive."""

import argparse
import json
import sqlite3
from contextlib import closing
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from audit import audit
from e01 import digest
from e05 import hourly
from engine import simulate
from market import STEP, SYMBOLS, validate
from orders import Orders
from recovery import reconcile
from stream import Feed
from vision import history

END = 1796083200000
START = END - 960 * STEP


class InterruptedSubmission(Exception):
    """Simulated lost acknowledgement directly after durable intent creation."""


class PaperExecution:
    def __init__(self, db, *, interrupt=False, fail_stop=False, delay_at=None):
        self.db = db
        db.execute("PRAGMA journal_mode=WAL")
        self.feed = Feed(db)
        self.orders = Orders(db)
        db.execute("""CREATE TABLE IF NOT EXISTS simulated_receipts(
            client TEXT PRIMARY KEY, symbol TEXT NOT NULL, lots INTEGER NOT NULL,
            first_fill INTEGER NOT NULL)""")
        self.interrupt = interrupt
        self.fail_stop = fail_stop
        self.delay_at = delay_at
        self.open_fills = {}
        self.lookups = 0

    def advance(self, closed):
        for symbol, bar in closed.items():
            delay = 120000 if bar.t == self.delay_at else 0
            self.feed.push(symbol, bar, bar.t + STEP + delay)

    def allows(self, symbol, t, side):
        if self.feed.paused():
            return False
        decision = self.db.execute(
            "SELECT state,side,received FROM decisions WHERE symbol=? AND stamp=?",
            (symbol, t - STEP),
        ).fetchone()
        return decision == ("signal", side, t)

    def open(self, symbol, t, lots, side=1, stop_price=None):
        client = f"{symbol}-{t}"
        outcome = self.orders.plan(client, symbol, lots, side, stop_price)
        if outcome == "blocked":
            return 0, False
        if outcome == "submit":
            # The exchange accepts the intent before the simulated acknowledgement loss.
            first = max(1, lots // 2)
            with self.db:
                self.db.execute(
                    "INSERT INTO simulated_receipts VALUES(?,?,?,?)",
                    (client, symbol, lots, first),
                )
            if self.interrupt:
                raise InterruptedSubmission(client)
        else:
            self.lookups += 1
            receipt = self.db.execute(
                "SELECT symbol,lots,first_fill FROM simulated_receipts WHERE client=?",
                (client,),
            ).fetchone()
            if (
                receipt is None
                or receipt[:2] != (symbol, lots)
                or not 0 < receipt[2] <= lots
            ):
                raise ValueError("Unconfirmed exchange receipt")
            first = receipt[2]
        self.orders.observe(client, 1, first, 0)
        if self.fail_stop:
            self.orders.observe(client, 2, first, 0, stop_failed=True)
            filled = first
        else:
            self.orders.observe(client, 2, first, first)
            if first < lots:
                self.orders.observe(client, 3, lots, first)
                self.orders.observe(client, 4, lots, lots)
            filled = lots
        self.open_fills[client] = filled
        return filled, self.fail_stop

    def close(self, symbol, opened):
        client = f"{symbol}-{opened}"
        filled = self.open_fills.pop(client)
        self.orders.observe(client, 5, filled, 0, filled, terminal=True)


def exercise(path, data, rules, *, restart=False, **options):
    def execute(adapter):
        return simulate(
            data,
            rules,
            200,
            max_bars=48,
            entry_rule=partial(hourly, mode="range"),
            execution=adapter,
        )

    if restart:
        with closing(sqlite3.connect(path)) as db:
            try:
                execute(PaperExecution(db, interrupt=True, **options))
            except InterruptedSubmission:
                pass
            else:
                raise ValueError("No entry to interrupt")
    with closing(sqlite3.connect(path)) as db:
        adapter = PaperExecution(db, **options)
        events, metrics = execute(adapter)
        metrics["journal_sha256"] = digest(events)
        audit(events, metrics, 1)
        book = reconcile(db, "replay", events, metrics)
        actions = dict(
            db.execute("SELECT action,count(*) FROM actions GROUP BY action")
        )
        reasons = {}
        for e in events:
            if "reason" in e:
                reasons[e["reason"]] = reasons.get(e["reason"], 0) + 1
        entries = [e for e in events if e["kind"] == "entry"]
        if (
            actions.get("submit", 0) != len(entries)
            or db.execute("SELECT COUNT(*) FROM simulated_receipts").fetchone()[0]
            != len(entries)
            or adapter.open_fills
            or db.execute(
                "SELECT 1 FROM intents WHERE terminal=0 OR filled!=closed OR protected!=0"
            ).fetchone()
        ):
            raise ValueError("Unreconciled orders")
        return {
            "actions": actions,
            "reasons": reasons,
            "lookups": adapter.lookups,
            "first_entry": entries[0]["bar_utc"] if entries else None,
            "cash": book["cash"],
            "frozen": bool(db.execute("SELECT 1 FROM intents WHERE frozen").fetchone()),
            "metrics": metrics,
        }


def annotate(events, feed):
    return [
        {"symbol": e["symbol"], "at": e["bar_utc"], "news": feed.context(e["bar_utc"])}
        for e in events
        if e["kind"] == "entry"
    ]


def run(with_news=False):
    data, rules = {}, {}
    for s in SYMBOLS:
        rules[s], rows = history(s, 2026, 11)
        data[s] = [b for b in rows if START <= b.t < END]
        validate(s, rules[s], data[s], START, END)
    with TemporaryDirectory() as folder:
        root = Path(folder)
        normal = exercise(root / "normal", data, rules)
        baseline, _ = simulate(
            data, rules, 200, max_bars=48, entry_rule=partial(hourly, mode="range")
        )
        if digest(baseline) != normal["metrics"]["journal_sha256"]:
            raise ValueError("Feed adapter changed baseline fills")
        if with_news:
            from news import News

            with closing(sqlite3.connect("data/news.sqlite3")) as db:
                context = annotate(baseline, News(db))
            Path("runs").mkdir(exist_ok=True)
            Path("runs/news-rehearsal.json").write_text(
                json.dumps(context, indent=2) + "\n"
            )
        restarted = exercise(root / "restart", data, rules, restart=True)
        if (
            restarted["metrics"] != normal["metrics"]
            or restarted["actions"] != normal["actions"]
            or restarted["lookups"] != 1
        ):
            raise ValueError("Restart changed execution")
        failed = exercise(root / "stop", data, rules, fail_stop=True)
        delayed = exercise(
            root / "delay", data, rules, delay_at=normal["first_entry"] - STEP
        )
        if (
            not failed["frozen"]
            or failed["actions"].get("reduce_only_close") != 1
            or not delayed["reasons"].get("feed")
        ):
            raise ValueError("Fault was not exercised")
        report = {
            "source": "Binance Data Vision",
            "checksums": {symbol: digest(bars) for symbol, bars in data.items()},
            "start": START,
            "end": END,
            "normal": normal,
            "restart": restarted,
            "failure": failed,
            "delayed": delayed,
        }
        Path("reports/rehearsal.json").write_text(json.dumps(report, indent=2) + "\n")
        for key in ("normal", "restart", "failure", "delayed"):
            row = report[key]
            print(key, row["actions"], row["reasons"], row["cash"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--news", action="store_true")
    run(parser.parse_args().news)
