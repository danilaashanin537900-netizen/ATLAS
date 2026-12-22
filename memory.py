"""Transactional research snapshots. No trading state or exchange credentials."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from dashboard import build, load_reports
from e01 import digest

DATABASE = Path("data/atlas.sqlite3")
SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots(
    id TEXT PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP,
    protocol TEXT NOT NULL, reports TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events(
    snapshot TEXT NOT NULL REFERENCES snapshots(id),
    trial TEXT NOT NULL, sequence INTEGER NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (snapshot,trial,sequence)
) WITHOUT ROWID;
"""


def verify(protocol, periods, journals):
    hashes = {}
    for period, report in periods.items():
        for key, metrics in report["results"].items():
            trial = f"{period}-{key}"
            rows = journals[trial]
            if any(row["id"] != i for i, row in enumerate(rows, 1)):
                raise ValueError(f"{trial}: event sequence gap")
            hashes[trial] = digest(rows)
            if hashes[trial] != metrics["journal_sha256"]:
                raise ValueError(f"{trial}: changed events")
    if set(hashes) != set(journals):
        raise ValueError("Unexpected trials")
    return digest([protocol, periods, hashes])


def append(db, source):
    protocol, periods, journals = source
    key = verify(*source)
    db.executescript(SCHEMA)
    with db:
        inserted = db.execute(
            "INSERT OR IGNORE INTO snapshots(id,protocol,reports) VALUES(?,?,?)",
            (key, json.dumps(protocol), json.dumps(periods)),
        )
        if inserted.rowcount:
            db.executemany(
                "INSERT INTO events VALUES(?,?,?,?)",
                (
                    (key, trial, row["id"], json.dumps(row))
                    for trial, events in journals.items()
                    for row in events
                ),
            )
        read(db, key)
    return key


def read(db, key):
    record = db.execute(
        "SELECT protocol,reports FROM snapshots WHERE id=?", (key,)
    ).fetchone()
    if not record:
        raise ValueError("Unknown snapshot")
    protocol, periods = map(json.loads, record)
    journals = {
        f"{period}-{trial}": []
        for period, report in periods.items()
        for trial in report["results"]
    }
    for trial, sequence, body in db.execute(
        "SELECT trial,sequence,body FROM events WHERE snapshot=? ORDER BY trial,sequence",
        (key,),
    ):
        event = json.loads(body)
        if sequence != event["id"]:
            raise ValueError("Mismatched event identifier")
        journals[trial].append(event)
    if verify(protocol, periods, journals) != key:
        raise ValueError("Snapshot checksum mismatch")
    return protocol, periods, journals


def check(db):
    if (
        db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
        or db.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise ValueError("Database integrity failure")
    keys = [row[0] for row in db.execute("SELECT id FROM snapshots ORDER BY rowid")]
    if not keys:
        raise ValueError("Empty database")
    for key in keys:
        read(db, key)
    return keys


def copy_verified(db, destination):
    destination.parent.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile(dir=destination.parent) as temp:
        with closing(sqlite3.connect(temp.name)) as target:
            db.backup(target)
            check(target)
        # No overwrite, including concurrent restore attempts.
        os.link(temp.name, destination)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=("import", "verify", "backup", "restore", "panel")
    )
    parser.add_argument("--db", type=Path, default=DATABASE)
    parser.add_argument("--file", type=Path)
    parser.add_argument("--snapshot")
    args = parser.parse_args()
    if args.action in ("backup", "restore") and not args.file:
        parser.error("--file is required")
    if args.action == "import":
        args.db.parent.mkdir(exist_ok=True, parents=True)
        with closing(sqlite3.connect(args.db)) as db:
            print(append(db, load_reports()))
        return
    path = args.file if args.action == "restore" else args.db
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if args.action == "backup":
            copy_verified(db, args.file)
        elif args.action == "restore":
            copy_verified(db, args.db)
        elif args.action == "verify":
            print(check(db))
        else:
            build(read(db, args.snapshot or check(db)[-1]))


if __name__ == "__main__":
    main()
