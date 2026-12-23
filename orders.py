"""Offline demo order reconciliation, all quantities in integer lot steps."""

import json
import sqlite3
from contextlib import closing

from inventory import compare, trigger

SNAPSHOT_TTL_MS = 60_000


class Orders:
    def __init__(self, db):
        self.db = db
        db.executescript("""
        CREATE TABLE IF NOT EXISTS intents(
            client_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, lots INTEGER NOT NULL,
            revision INTEGER DEFAULT -1, filled INTEGER DEFAULT 0,
            protected INTEGER DEFAULT 0, closed INTEGER DEFAULT 0,
            terminal INTEGER DEFAULT 0, frozen INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS actions(
            client_id TEXT, revision INTEGER, action TEXT, lots INTEGER,
            PRIMARY KEY(client_id,revision,action)
        );
        CREATE TABLE IF NOT EXISTS outages_orders(
            generation INTEGER PRIMARY KEY, lost_ms INTEGER NOT NULL,
            restored_ms INTEGER
        );
        CREATE TABLE IF NOT EXISTS pending_checks(
            generation INTEGER, client_id TEXT, checked_ms INTEGER,
            PRIMARY KEY(generation,client_id)
        );
        CREATE TABLE IF NOT EXISTS account_checks(
            id INTEGER PRIMARY KEY, generation INTEGER, checked_ms INTEGER,
            captured_ms INTEGER, issues TEXT NOT NULL
        );
        """)
        with db:
            db.execute("BEGIN IMMEDIATE")
            if "side" not in {
                row[1] for row in db.execute("PRAGMA table_info(intents)")
            }:
                db.execute(
                    "ALTER TABLE intents ADD COLUMN side INTEGER CHECK(side IN (-1,1))"
                )

            if "stop_price" not in {
                row[1] for row in db.execute("PRAGMA table_info(intents)")
            }:
                db.execute("ALTER TABLE intents ADD COLUMN stop_price TEXT")

    def disconnect(self, now):
        """Fence every open order, including protected positions, on loss of contact."""
        if type(now) is not int or now < 0:
            raise ValueError("Invalid outage time")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            last = self.db.execute(
                "SELECT generation,lost_ms,restored_ms FROM outages_orders ORDER BY generation DESC LIMIT 1"
            ).fetchone()
            if last and now < max(last[1], last[2] or 0):
                raise ValueError("Clock reversal")
            if last and last[2] is None:
                return last[0]
            generation = self.db.execute(
                "INSERT INTO outages_orders(lost_ms) VALUES(?)", (now,)
            ).lastrowid
            self.db.execute(
                """INSERT INTO pending_checks(generation,client_id)
                SELECT ?,client_id FROM intents WHERE terminal=0 OR filled>closed OR protected>0""",
                (generation,),
            )
            return generation

    def pending(self, generation, now):
        """Return order IDs that still prevent resuming, including expired checks."""
        return [
            row[0]
            for row in self.db.execute(
                """SELECT p.client_id FROM pending_checks p LEFT JOIN intents i USING(client_id)
               WHERE p.generation=? AND (i.client_id IS NULL OR p.checked_ms IS NULL
               OR p.checked_ms NOT BETWEEN ? AND ? OR i.terminal=0
               OR i.filled-i.closed!=i.protected OR i.frozen)
               ORDER BY p.client_id""",
                (generation, now - SNAPSHOT_TTL_MS, now),
            )
        ]

    def reconnect(self, generation, now, snapshot=None):
        """Release only after every affected order is terminal and exposure reconciles."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT generation,lost_ms FROM outages_orders WHERE restored_ms IS NULL"
            ).fetchone()
            if not row or row[0] != generation or type(now) is not int or now < row[1]:
                raise ValueError("Invalid recovery generation or time")
            issues = compare(self.db, snapshot, generation, now, SNAPSHOT_TTL_MS)
            if self.pending(generation, now):
                issues.append("pending_orders")
            captured = None
            if (
                snapshot
                and snapshot.generation == generation
                and type(snapshot.captured_ms) is int
                and 0 <= snapshot.captured_ms <= now
            ):
                captured = snapshot.captured_ms
            self.db.execute(
                "INSERT INTO account_checks(generation,checked_ms,captured_ms,issues) VALUES(?,?,?,?)",
                (generation, now, captured, json.dumps(issues)),
            )
            if issues:
                return False
            self.db.execute(
                "UPDATE outages_orders SET restored_ms=? WHERE generation=?",
                (now, generation),
            )
            return True

    def plan(self, client_id, symbol, lots, side=1, stop_price=None):
        price = trigger(stop_price) if stop_price is not None else None
        if type(side) is not int or side not in (-1, 1):
            raise ValueError("Invalid direction")
        if not client_id or not symbol or type(lots) is not int or lots < 1:
            raise ValueError("Invalid intent")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            existing = self.db.execute(
                "SELECT symbol,lots,side,stop_price FROM intents WHERE client_id=?",
                (client_id,),
            ).fetchone()
            if existing:
                if existing[:3] != (symbol, lots, side) or (
                    price is not None
                    and (existing[3] is None or trigger(existing[3]) != price)
                ):
                    raise ValueError("Client ID collision")
                return "lookup"
            if self.db.execute(
                "SELECT 1 FROM outages_orders WHERE restored_ms IS NULL"
            ).fetchone():
                return "blocked"
            if self.db.execute(
                "SELECT 1 FROM intents WHERE frozen OR revision<0 OR filled-closed!=protected OR (symbol=? AND (terminal=0 OR filled>closed))",
                (symbol,),
            ).fetchone():
                return "blocked"
            self.db.execute(
                "INSERT INTO intents(client_id,symbol,lots,side,stop_price) VALUES(?,?,?,?,?)",
                (
                    client_id,
                    symbol,
                    lots,
                    side,
                    str(price) if price is not None else None,
                ),
            )
            self.db.execute(
                "INSERT INTO actions VALUES(?,-1,'submit',?)", (client_id, lots)
            )
            return "submit"

    def observe(
        self,
        client_id,
        revision,
        filled,
        protected,
        closed=0,
        *,
        terminal=False,
        stop_failed=False,
        recovery=None,
    ):
        """Process a full exchange snapshot. Record planned actions once per revision."""
        if any(
            type(x) is not int or x < 0 for x in (revision, filled, protected, closed)
        ):
            raise ValueError("Invalid snapshot")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT revision,lots,filled,closed,terminal,frozen,protected FROM intents WHERE client_id=?",
                (client_id,),
            ).fetchone()
            if not row:
                raise ValueError("Unknown intent")
            last, requested, previous, exited, done, was_frozen, covered = row
            if revision < last:
                return []
            if recovery is None and revision > last:
                self.db.execute(
                    """UPDATE pending_checks SET checked_ms=NULL
                    WHERE client_id=? AND generation IN
                    (SELECT generation FROM outages_orders WHERE restored_ms IS NULL)""",
                    (client_id,),
                )
            if recovery is not None:
                generation, timestamp = recovery
                if type(timestamp) is not int:
                    raise ValueError("Invalid snapshot time")
                updated = self.db.execute(
                    """UPDATE pending_checks SET checked_ms=?
                    WHERE generation=? AND client_id=? AND (checked_ms IS NULL OR checked_ms<=?)
                    AND generation IN (SELECT generation FROM outages_orders
                    WHERE restored_ms IS NULL AND lost_ms<=?)""",
                    (timestamp, generation, client_id, timestamp, timestamp),
                )
                if not updated.rowcount:
                    raise ValueError("Stale or unrelated snapshot")
            terminal = bool(terminal or filled == requested)
            frozen = bool(was_frozen or stop_failed)
            if revision == last:
                if (filled, closed, protected, terminal, frozen) != (
                    previous,
                    exited,
                    covered,
                    done,
                    bool(was_frozen),
                ):
                    raise ValueError("Conflicting snapshot")
                return []
            if (
                not previous <= filled <= requested
                or not exited <= closed <= filled
                or (done and (not terminal or filled != previous))
            ):
                raise ValueError("Inconsistent execution history")
            live = filled - closed
            actions = []
            if frozen:
                if not terminal and (not was_frozen or filled != previous):
                    actions.append(("cancel_remaining", requested - filled))
                if live and (not was_frozen or live != previous - exited):
                    actions.append(("reduce_only_close", live))
            elif protected != live and (
                protected != covered or live != previous - exited
            ):
                actions.append(("set_protection", live))
            self.db.execute(
                "UPDATE intents SET revision=?,filled=?,protected=?,closed=?,terminal=?,frozen=? WHERE client_id=?",
                (revision, filled, protected, closed, terminal, frozen, client_id),
            )
            self.db.executemany(
                "INSERT INTO actions VALUES(?,?,?,?)",
                ((client_id, revision, action, lots) for action, lots in actions),
            )
            return actions


if __name__ == "__main__":
    with closing(sqlite3.connect(":memory:")) as db:
        orders = Orders(db)
        print(orders.plan("demo-1", "BTCUSDT", 10))
        print(orders.plan("demo-1", "BTCUSDT", 10))
        print(orders.observe("demo-1", 1, 3, 0))
        print(orders.observe("demo-1", 2, 3, 0, stop_failed=True))
        print(orders.observe("demo-1", 3, 3, 0, 3, terminal=True))
        print(orders.plan("demo-2", "ETHUSDT", 1))
