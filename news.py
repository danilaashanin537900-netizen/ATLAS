"""Read-only Federal Reserve RSS collector and point-in-time news context."""

import argparse
import json
import sqlite3
import time
from contextlib import closing
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

SOURCE = "https://www.federalreserve.gov/feeds/press_monetary.xml"
LIMIT = 1_000_000
DAY = 86400000


def parse(raw):
    if (
        len(raw) > LIMIT
        or b"\x00" in raw
        or "<!DOCTYPE" in raw.decode("utf-8-sig").upper()
    ):
        raise ValueError("Invalid RSS document")
    entries = {}
    for item in ElementTree.fromstring(raw).findall("./channel/item"):
        title = " ".join(item.findtext("title", "").split())
        link = item.findtext("link", "").strip()
        url = urlsplit(link)
        if (
            not title
            or url.scheme != "https"
            or url.netloc != "www.federalreserve.gov"
            or not url.path.startswith("/newsevents/pressreleases/")
        ):
            raise ValueError("Invalid Fed item")
        stamp = parsedate_to_datetime(item.findtext("pubDate", ""))
        if stamp.tzinfo is None:
            raise ValueError("Missing timezone")
        value = (title, int(stamp.timestamp()) * 1000)
        if entries.setdefault(link, value) != value:
            raise ValueError("Conflicting items")
    if not entries:
        raise ValueError("Empty feed")
    return entries


def fetch():
    request = Request(
        SOURCE,
        headers={
            "User-Agent": "ATLAS/1.0 RSS reader (+https://github.com/danilaashanin537900-netizen/ATLAS)"
        },
    )
    with urlopen(request, timeout=15) as response:
        if response.geturl() != SOURCE:
            raise ValueError("Unexpected RSS redirect")
        return response.read(LIMIT + 1)


class News:
    def __init__(self, db):
        self.db = db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS fed_polls(
                id INTEGER PRIMARY KEY, received INTEGER NOT NULL, error TEXT);
            CREATE TABLE IF NOT EXISTS fed_versions(
                link TEXT NOT NULL, poll INTEGER NOT NULL REFERENCES fed_polls(id),
                title TEXT NOT NULL, published INTEGER NOT NULL,
                PRIMARY KEY(link,poll));
        """)

    def poll(self, loader=fetch, clock=lambda: time.time_ns() // 1000000):
        error = None
        try:
            entries = parse(loader())
        except (
            OSError,
            HTTPException,
            ValueError,
            OverflowError,
            ElementTree.ParseError,
        ) as exc:
            entries = {}
            error = type(exc).__name__
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            received = clock()
            last = self.db.execute("SELECT max(received) FROM fed_polls").fetchone()[0]
            if last is not None and received < last:
                raise ValueError("Clock moved backwards")
            poll = self.db.execute(
                "INSERT INTO fed_polls(received,error) VALUES(?,?)", (received, error)
            ).lastrowid
            added = 0
            for link, value in entries.items():
                previous = self.db.execute(
                    "SELECT title,published FROM fed_versions WHERE link=? ORDER BY poll DESC LIMIT 1",
                    (link,),
                ).fetchone()
                if previous != value:
                    self.db.execute(
                        "INSERT INTO fed_versions VALUES(?,?,?,?)", (link, poll, *value)
                    )
                    added += 1
        return {
            "received": received,
            "items": len(entries),
            "added": added,
            "error": error,
        }

    def context(self, at):
        last = self.db.execute(
            "SELECT received,error FROM fed_polls WHERE received<=? ORDER BY id DESC LIMIT 1",
            (at,),
        ).fetchone()
        if not last:
            return {"status": "unavailable", "items": []}
        status = "error" if last[1] else "stale" if at - last[0] > 900000 else "ok"
        rows = self.db.execute(
            """
            WITH known AS (
                SELECT link,title,published,received,
                    row_number() OVER (PARTITION BY link ORDER BY poll DESC) AS version
                FROM fed_versions JOIN fed_polls ON poll=id WHERE received<=?
            )
            SELECT link,title,published,received FROM known
            WHERE version=1 AND published BETWEEN ? AND ? ORDER BY published DESC,link
        """,
            (at, at - DAY, at),
        )
        return {
            "status": status,
            "last_poll": last[0],
            "items": [
                {
                    "link": link,
                    "title": title,
                    "published": published,
                    "received": received,
                }
                for link, title, published, received in rows
            ],
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--watch", action="store_true", help="Poll every five minutes")
    args = parser.parse_args()
    Path("data").mkdir(exist_ok=True)
    with closing(sqlite3.connect("data/news.sqlite3")) as db:
        feed = News(db)
        while True:
            result = feed.poll()
            print(
                json.dumps({**result, "context": feed.context(result["received"])}),
                flush=True,
            )
            if not args.watch:
                raise SystemExit(int(bool(result["error"])))
            time.sleep(300)
