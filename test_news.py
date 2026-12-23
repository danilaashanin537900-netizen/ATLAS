import sqlite3
import unittest
from email.utils import formatdate

from news import DAY, News, parse
from rehearsal import annotate

T = 1700000000000
LINK = "https://www.federalreserve.gov/newsevents/pressreleases/example.htm"


def rss(title="Original", stamp=T, link=LINK):
    date = formatdate(stamp / 1000, usegmt=True)
    return f"""<rss><channel><item><title>{title}</title><link>{link}</link>
        <pubDate>{date}</pubDate></item></channel></rss>""".encode()


class NewsTests(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.feed = News(db)

    def store(self, raw, at):
        return self.feed.poll(lambda: raw, lambda: at)

    def test_revision_and_replay(self):
        self.assertEqual(self.store(rss(), T + 100)["added"], 1)
        self.assertEqual(self.store(rss(), T + 200)["added"], 0)
        self.assertEqual(self.store(rss("Correction"), T + 300)["added"], 1)
        events = [
            {"kind": "entry", "symbol": "ETHUSDT", "bar_utc": T + i}
            for i in (99, 200, 300)
        ]
        first, second, third = [e["news"] for e in annotate(events, self.feed)]
        self.assertEqual(first, {"status": "unavailable", "items": []})
        self.assertEqual(second["items"][0]["received"], T + 100)
        self.assertEqual(second["items"][0]["title"], "Original")
        self.assertEqual(third["items"][0]["title"], "Correction")
        self.assertEqual(self.feed.context(T + DAY + 1)["items"], [])

    def test_future_and_stale(self):
        self.store(rss(stamp=T + 1000), T)
        self.assertEqual(self.feed.context(T)["items"], [])
        self.assertEqual(len(self.feed.context(T + 1000)["items"]), 1)
        self.assertEqual(self.feed.context(T + 900001)["status"], "stale")

    def test_failure_and_recovery(self):
        self.store(rss(), T)
        self.store(b"<rss/>", T + 1)
        self.assertEqual(self.feed.context(T + 1)["status"], "error")
        self.assertEqual(self.feed.context(T)["status"], "ok")
        self.assertEqual(self.store(rss(), T + 2)["added"], 0)
        self.assertEqual(self.feed.context(T + 2)["status"], "ok")
        with self.assertRaises(ValueError):
            self.store(rss(), T - 1)

    def test_invalid_feed(self):
        for raw in (
            rss(link="https://example.org/"),
            rss(title=""),
            b"<!DOCTYPE rss>" + rss(),
            b"<rss/>",
        ):
            with self.assertRaises(ValueError):
                parse(raw)
