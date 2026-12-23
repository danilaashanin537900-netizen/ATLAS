"""Simulate six hours without order acknowledgements using a virtual clock."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from inventory import Page, Snapshot, assemble
from market import STEP
from rehearsal import InterruptedSubmission, PaperExecution


def exercise(path):
    stamp = json.loads(Path("reports/rehearsal.json").read_text())["normal"][
        "first_entry"
    ]
    with closing(sqlite3.connect(path)) as db:
        adapter = PaperExecution(db, interrupt=True)
        try:
            adapter.open("ETHUSDT", stamp, 10, stop_price="1500.50")
        except InterruptedSubmission as exc:
            client = exc.args[0]
        else:
            raise RuntimeError("Acknowledgement loss was not triggered")
        generation = adapter.orders.disconnect(stamp + 1000)

    blocked = 0
    for i in range(1, 25):
        now = stamp + i * STEP
        with closing(sqlite3.connect(path)) as db:
            orders = PaperExecution(db).orders
            if orders.pending(generation, now) != [client] or orders.reconnect(
                generation, now
            ):
                raise RuntimeError("Unknown order released")
            if orders.plan(f"SOLUSDT-{now}", "SOLUSDT", 3) != "blocked":
                raise RuntimeError("Entry during outage")
            blocked += 1

    with closing(sqlite3.connect(path)) as db:
        orders = PaperExecution(db).orders
        first = db.execute(
            "SELECT first_fill FROM simulated_receipts WHERE client=?", (client,)
        ).fetchone()[0]
        protection = orders.observe(client, 1, first, 0, recovery=(generation, now))
        if orders.reconnect(generation, now):
            raise RuntimeError("Unprotected position released")
        # A late fill arrived while cancellation was pending.
        total = first + 2
        adjustment = orders.observe(
            client, 2, total, first, terminal=True, recovery=(generation, now + 1)
        )
        if orders.reconnect(generation, now + 1):
            raise RuntimeError("Insufficient protection")
        orders.observe(
            client, 3, total, total, terminal=True, recovery=(generation, now + 2)
        )
        mismatches = {}
        for i, (name, positions, stops, entries) in enumerate(
            (
                (
                    "unknown",
                    (("ETHUSDT", total), ("BTCUSDT", 1)),
                    ((client, "ETHUSDT", -total, "1500.5", True),),
                    (),
                ),
                ("missing_stop", (("ETHUSDT", total),), (), ()),
                (
                    "wrong_side",
                    (("ETHUSDT", -total),),
                    ((client, "ETHUSDT", -total, "1500.5", True),),
                    (),
                ),
                (
                    "extra_order",
                    (("ETHUSDT", total),),
                    ((client, "ETHUSDT", -total, "1500.5", True),),
                    ("untracked",),
                ),
            ),
            3,
        ):
            snapshot = Snapshot(generation, now + i, True, positions, stops, entries)
            if orders.reconnect(generation, now + i, snapshot):
                raise RuntimeError("Account discrepancy ignored")
            mismatches[name] = json.loads(
                db.execute(
                    "SELECT issues FROM account_checks ORDER BY id DESC LIMIT 1"
                ).fetchone()[0]
            )
        for name, price, flag in (
            ("price", "1500.51", True),
            ("reduce_only", "1500.50", False),
        ):
            bad = Snapshot(
                generation,
                now + 7,
                True,
                (("ETHUSDT", total),),
                ((client, "ETHUSDT", -total, price, flag),),
                (),
            )
            if orders.reconnect(generation, now + 7, bad):
                raise RuntimeError("Unsafe stop accepted")
            mismatches[name] = json.loads(
                db.execute(
                    "SELECT issues FROM account_checks ORDER BY id DESC LIMIT 1"
                ).fetchone()[0]
            )
        first_page = Page(
            generation,
            now + 8,
            "account-1",
            None,
            "next",
            (("ETHUSDT", total),),
            (),
            (),
        )
        last_page = Page(
            generation,
            now + 8,
            "account-1",
            "next",
            None,
            (),
            ((client, "ETHUSDT", -total, "1500.500", True),),
            (),
        )
        if orders.reconnect(generation, now + 8, assemble([first_page])):
            raise RuntimeError("Truncated snapshot accepted")
        mismatches["truncated"] = json.loads(
            db.execute(
                "SELECT issues FROM account_checks ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
        )
        if not orders.reconnect(generation, now + 8, assemble([first_page, last_page])):
            raise RuntimeError("Verified recovery failed")
        if orders.plan(client, "ETHUSDT", 10) != "lookup":
            raise RuntimeError("Duplicate submission")
        orders.observe(client, 4, total, 0, total, terminal=True)
        submissions = db.execute(
            "SELECT COUNT(*) FROM actions WHERE action='submit' AND client_id=?",
            (client,),
        ).fetchone()[0]
        if submissions != 1 or orders.plan("next", "SOLUSDT", 3) != "submit":
            raise RuntimeError("Unexpected post-recovery state")
        return {
            "discrepancies": mismatches,
            "outage_hours": 6,
            "blocked_attempts": blocked,
            "original_submits": submissions,
            "first_protection": protection,
            "adjustment": adjustment,
            "closed_lots": total,
            "new_entry_allowed": True,
        }


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        result = exercise(Path(folder) / "replay.db")
    print(result)
    Path("reports/outage.json").write_text(json.dumps(result, indent=2) + "\n")
