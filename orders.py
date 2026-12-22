"""Offline demo order reconciliation, all quantities in integer lot steps."""

import sqlite3
from contextlib import closing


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
        """)

    def plan(self, client_id, symbol, lots):
        if not client_id or not symbol or type(lots) is not int or lots < 1:
            raise ValueError("Invalid intent")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            existing = self.db.execute(
                "SELECT symbol,lots FROM intents WHERE client_id=?", (client_id,)
            ).fetchone()
            if existing:
                if existing != (symbol, lots):
                    raise ValueError("Client ID collision")
                return "lookup"
            if self.db.execute(
                "SELECT 1 FROM intents WHERE frozen OR revision<0 OR filled-closed!=protected OR (symbol=? AND (terminal=0 OR filled>closed))",
                (symbol,),
            ).fetchone():
                return "blocked"
            self.db.execute(
                "INSERT INTO intents(client_id,symbol,lots) VALUES(?,?,?)",
                (client_id, symbol, lots),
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
