import unittest

from engine import signal, simulate
from inventory import Snapshot
from market import START, STEP, SYMBOLS, Bar, synthetic, validate


def sample(count=50):
    rows = [
        Bar(START + i * STEP, 100, 101, 99, 100, 1, 100, 101, 99, 100, None)
        for i in range(count)
    ]
    rows[20] = rows[20]._replace(high=104, close=103, volume=2)
    return rows


def replay(rows, symbols=SYMBOLS[:1], step=0.01, **kwargs):
    return simulate(
        {s: rows for s in symbols},
        {s: (step, step, 5, 1000) for s in symbols},
        200,
        **kwargs,
    )


class Experiment(unittest.TestCase):
    def test_two_day_breakout(self):
        from e05 import hourly

        rows = sample(196)
        rows[0] = rows[0]._replace(high=105, low=95)
        rows[-1] = rows[-1]._replace(high=107, low=93, close=105)
        self.assertIsNone(hourly(rows, "breakout48"))
        rows[-1] = rows[-1]._replace(close=106)
        self.assertEqual(hourly(rows, "breakout48")[0], 1)
        self.assertIsNone(hourly(rows[1:], "breakout48"))
        self.assertIsNone(hourly(rows[1:] + [sample(197)[-1]], "breakout48"))
        rows[-1] = rows[-1]._replace(close=95)
        self.assertIsNone(hourly(rows, "breakout48"))
        rows[-1] = rows[-1]._replace(close=94)
        self.assertEqual(hourly(rows, "breakout48")[0], -1)

    def test_two_day_entry_at_next_open(self):
        from functools import partial

        from e05 import hourly

        rows = sample(200)
        rows[195] = rows[195]._replace(high=106, close=105)
        rows[196] = rows[196]._replace(open=104, high=106, close=105)
        rule = partial(hourly, mode="breakout48")
        for future in (90, 120):
            rows[197] = rows[197]._replace(
                high=max(101, future), low=min(99, future), close=future
            )
            events, _ = replay(rows, entry_rule=rule, max_bars=48)
            entry = next(e for e in events if e["kind"] == "entry")
            self.assertEqual(entry["bar_utc"], rows[196].t)
            self.assertEqual(entry["quote"], 104)
            self.assertEqual(entry["side"], 1)

    def test_e06_criteria(self):
        from e06 import score

        pairs = [
            {
                "breakout48": {"net": 2, "return_pct": 1, "halted": False},
                "range": {"net": 1 if i < 4 else 2},
            }
            for i in range(7)
        ]
        self.assertTrue(score(pairs)["passed"])
        with self.assertRaises(ValueError):
            score(pairs[:-1])
        pairs[0]["range"]["net"] = 2
        self.assertFalse(score(pairs)["passed"])
        pairs[0]["range"]["net"] = 1
        pairs[0]["breakout48"]["halted"] = True
        self.assertFalse(score(pairs)["passed"])

    def test_quality(self):
        rules, rows = synthetic("BTCUSDT")
        validate("BTCUSDT", rules, rows)
        for invalid in [
            rows[1],
            rows[0]._replace(low=0),
            rows[0]._replace(funding=None),
            rows[0]._replace(volume=float("nan")),
        ]:
            with self.assertRaises(ValueError):
                validate("BTCUSDT", rules, [invalid] + rows[1:])

    def test_boundaries(self):
        rows = sample()[:21]
        self.assertEqual(signal(rows)[0], 1)
        self.assertAlmostEqual(signal(rows)[1], 1.5 * (13 * 2 + 5) / 14)
        rows[-1] = rows[-1]._replace(close=101)
        self.assertIsNone(signal(rows))
        rows[-1] = rows[-1]._replace(close=98, low=97, volume=1)
        self.assertEqual(signal(rows)[0], -1)
        self.assertIsNone(signal(rows, True))

    def test_clock_priority_and_limits(self):
        events, result = replay(sample(), SYMBOLS)
        self.assertEqual([x["symbol"] for x in events[:3]], list(SYMBOLS))
        self.assertEqual(events[2]["reason"], "position_limit")
        self.assertLessEqual(sum(e.get("risk", 0) for e in events), 2)
        self.assertEqual(events[0]["bar_utc"], START + 21 * STEP)
        self.assertEqual(events[-1]["bar_utc"], START + 36 * STEP)
        self.assertEqual(events[-1]["reason"], "timeout")
        self.assertAlmostEqual(sum(e.get("net", 0) for e in events), result["net"])
        self.assertEqual(replay(sample(), step=10)[0][0]["reason"], "size")

    def test_execution(self):
        rows = sample()
        rows[21] = rows[21]._replace(low=90, high=110)
        self.assertEqual(replay(rows)[0][1]["reason"], "stop")
        rows[21] = rows[21]._replace(mark_low=45)
        self.assertEqual(replay(rows)[0][1]["reason"], "liquidation")

    def test_funding_and_costs(self):
        rows = sample()
        rows[21] = rows[21]._replace(funding=0.01)
        rows[32] = rows[32]._replace(funding=0.001)
        events, result = replay(rows)
        self.assertAlmostEqual(result["funding"], -events[0]["qty"] * 0.1)
        self.assertAlmostEqual(
            result["net"], result["funding"] - result["fees"] - result["execution_cost"]
        )
        self.assertLess(replay(rows, slip=0.0004)[1]["net"], result["net"])
        self.assertEqual(replay(rows, variant="flat")[1]["net"], 0)

    def test_halt(self):
        rows = sample()
        rows[1] = rows[1]._replace(mark=55)
        events, result = replay(rows, variant="hold")
        self.assertTrue(result["halted"])
        self.assertEqual(events[-1]["reason"], "halt")

    def test_repeat_and_future(self):
        rows = sample()
        first = replay(rows)
        self.assertEqual(first, replay(rows))
        rows[30] = rows[30]._replace(high=200)
        self.assertNotEqual(first, replay(rows))

        def prefix(run):
            return [e for e in run[0] if e["bar_utc"] < rows[30].t]

        self.assertEqual(prefix(first), prefix(replay(rows)))

    def test_bybit_pages(self):
        from unittest.mock import patch

        import market

        def page(endpoint, symbol, **params):
            if endpoint == "instruments-info":
                return {
                    "list": [
                        {
                            "symbol": symbol,
                            "contractType": "LinearPerpetual",
                            "fundingInterval": 480,
                            "settleCoin": "USDT",
                            "lotSizeFilter": {
                                "qtyStep": "0.001",
                                "minOrderQty": "0.001",
                                "minNotionalValue": "5",
                                "maxMktOrderQty": "100",
                            },
                        }
                    ]
                }
            if endpoint == "funding/history":
                return {
                    "list": [
                        {
                            "symbol": symbol,
                            "fundingRateTimestamp": str(START),
                            "fundingRate": "0.0001",
                        }
                    ]
                }
            extra = ["12", "1200"] if endpoint == "kline" else []
            return {
                "symbol": symbol,
                "list": [
                    [str(t), "100", "101", "99", "100", *extra]
                    for t in reversed(range(params["start"], params["end"] + 1, STEP))
                ],
            }

        with (
            patch.object(market, "request", page),
            patch.object(market, "END", START + 32 * STEP),
        ):
            rules, rows = market.download("BTCUSDT")
            market.validate("BTCUSDT", rules, rows)
            self.assertEqual(rows[0].funding, 0.0001)
            self.assertEqual(rows[-1].volume, 12)

    def test_daily_pause(self):
        rows = sample()
        rows[22] = rows[22]._replace(funding=0.15, high=110, close=109)
        events, _ = replay(rows)
        self.assertIn("daily", [e.get("reason") for e in events])


class ArchiveTest(unittest.TestCase):
    def test_roundtrip(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from zipfile import ZipFile

        from archive import export, read_asset

        with TemporaryDirectory() as folder:
            path = Path(folder) / "sample.zip"
            export(path, synthetic)
            for s in SYMBOLS:
                self.assertEqual(read_asset(path, s), synthetic(s))
            with self.assertRaises(FileExistsError):
                export(path, synthetic)
            bad = path.with_name("bad.zip")
            with ZipFile(path) as source, ZipFile(bad, "w") as dest:
                for name in source.namelist():
                    content = source.read(name)
                    dest.writestr(name, b"[]" if name == "BTCUSDT.json" else content)
            with self.assertRaisesRegex(ValueError, "checksum"):
                read_asset(bad, "BTCUSDT")

    def test_no_partial_output(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from archive import export

        def failed(symbol):
            raise OSError("no connection")

        with TemporaryDirectory() as folder:
            path = Path(folder) / "sample.zip"
            with self.assertRaises(OSError):
                export(path, failed)
            self.assertFalse(path.exists())


class OkxTest(unittest.TestCase):
    def test_require_historical_funding(self):
        from unittest.mock import patch

        import check_okx

        contract = {"instId": "BTC-USDT-SWAP", "ctType": "linear", "settleCcy": "USDT"}
        candle = [[str(START), "1"]]
        for offset in (0, STEP):
            rate = {
                **contract,
                "fundingTime": str(START + offset),
                "realizedRate": "0.0001",
            }
            with patch.object(
                check_okx, "fetch", side_effect=[[contract], candle, candle, [rate]]
            ):
                self.assertEqual(
                    check_okx.probe("BTCUSDT"), ["realized funding"] if offset else []
                )


class Filters(unittest.TestCase):
    def test_closed_hours_and_funding(self):
        from engine import filter_passes

        rows = sample(82)
        rows[79] = rows[79]._replace(close=101)
        rows[80] = rows[80]._replace(close=98, funding=-0.0001)
        self.assertTrue(filter_passes("trend", rows, 1))
        self.assertFalse(filter_passes("trend", rows, -1))
        self.assertTrue(filter_passes("funding", rows, 1))
        self.assertFalse(filter_passes("funding", rows, -1))
        self.assertFalse(filter_passes("funding", rows[:79], 1))
        self.assertFalse(filter_passes("volatility", rows[:63], 1))
        rows[-1] = rows[-1]._replace(high=150)
        self.assertFalse(filter_passes("volatility", rows, 1))


class ResearchReport(unittest.TestCase):
    def test_published_journals(self):
        from dashboard import collect
        from engine import FEE

        periods = collect()["periods"]
        self.assertEqual(len(periods), 7)
        for period in periods.values():
            self.assertEqual(len(period["results"]), 12 if "protocol" in period else 6)
            for report in period["results"].values():
                positions = {}
                for event in report["events"]:
                    _, kind, symbol, _, net, price, _, qty, fee, amount, *_ = event
                    if kind == "entry":
                        self.assertNotIn(symbol, positions)
                        self.assertAlmostEqual(fee, abs(qty) * price * FEE)
                        positions[symbol] = [qty, price, -fee]
                    elif kind == "funding":
                        positions[symbol][2] += amount
                    elif kind == "exit":
                        size, entry, costs = positions.pop(symbol)
                        self.assertAlmostEqual(
                            net,
                            (price - entry) * size + costs - abs(size) * price * FEE,
                        )
                self.assertFalse(positions)


class CostFilter(unittest.TestCase):
    def test_cost_threshold_for_both_sides(self):
        from engine import filter_passes

        rows = sample()[:1]
        for side in (-1, 1):
            self.assertFalse(filter_passes("cost_gate", rows, side, 0.849))
            self.assertTrue(filter_passes("cost_gate", rows, side, 0.851))


class TrainedSelector(unittest.TestCase):
    def test_feature_clock_and_rejection(self):
        rows = sample()
        rows[21] = rows[21]._replace(open=107)
        observations = []

        def reject(side, relative_stop):
            observations.append((side, relative_stop))
            return False

        events, metrics = replay(rows, selector=reject)
        expected = signal(rows[:21])
        self.assertEqual(observations[0], (expected[0], expected[1] / rows[20].close))
        self.assertEqual(events[0]["reason"], "model")
        self.assertEqual(metrics["net"], 0)


class HoldingPeriod(unittest.TestCase):
    def test_longer_timeout_and_stop(self):
        rows = sample(80)
        events, _ = replay(rows, max_bars=48)
        self.assertEqual(events[-1]["reason"], "timeout")
        self.assertEqual(events[-1]["bar_utc"], START + 68 * STEP)
        rows[40] = rows[40]._replace(low=90)
        self.assertEqual(replay(rows, max_bars=48)[0][-1]["reason"], "stop")
        self.assertEqual(replay(rows)[0][-1]["reason"], "timeout")
        with self.assertRaises(ValueError):
            replay(rows, max_bars=0)


class HourlyRules(unittest.TestCase):
    def test_only_closed_hours_and_reentry(self):
        from e05 import hourly

        rows = sample(196)
        rows[191] = rows[191]._replace(close=95, low=94)
        rows[-1] = rows[-1]._replace(close=99.5)
        self.assertEqual(hourly(rows, "range")[0], 1)
        self.assertIsNone(hourly(rows[:-1], "range"))
        self.assertIsNone(hourly(rows[1:] + [sample(197)[-1]], "range"))
        rows[195] = rows[195]._replace(close=94, low=93)
        self.assertIsNone(hourly(rows, "range"))

    def test_trend_cross(self):
        from e05 import hourly

        rows = sample(196)
        for i in range(112, 188):
            rows[i] = rows[i]._replace(close=101)
        rows[-1] = rows[-1]._replace(close=101)
        self.assertEqual(hourly(rows, "pullback")[0], 1)


class SnapshotTests(unittest.TestCase):
    def test_duplicates_rollback_and_damage(self):
        import sqlite3
        from contextlib import closing

        from e01 import digest
        from memory import append, check, read

        rows = [{"id": 1}, {"id": 2}]
        trials = {"test": {"results": {"base": {"journal_sha256": digest(rows)}}}}
        source = ({}, trials, {"test-base": rows})
        with closing(sqlite3.connect(":memory:")) as db:
            key = append(db, source)
            self.assertEqual(append(db, source), key)
            self.assertEqual(read(db, key), source)
            db.execute("""CREATE TRIGGER fail BEFORE INSERT ON events WHEN NEW.sequence=2
                          BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                append(db, ({"version": 2}, trials, source[2]))
            self.assertEqual(check(db), [key])
            db.execute("DELETE FROM events WHERE sequence=1")
            with self.assertRaises(ValueError):
                check(db)


class FeedSafety(unittest.TestCase):
    def test_checkpoint_and_fresh_window(self):
        import sqlite3
        from contextlib import closing
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from stream import Feed

        rows = sample(400)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "replay.db"
            with closing(sqlite3.connect(path)) as db:
                feed = Feed(db)
                for bar in rows[:196]:
                    state = feed.push("BTCUSDT", bar, bar.t + STEP)
                self.assertEqual(state, "ready")
            with closing(sqlite3.connect(path)) as db:
                feed = Feed(db)

                def push(i, delay=0):
                    return feed.push("BTCUSDT", rows[i], rows[i].t + STEP + delay)

                self.assertEqual(push(195), "duplicate_or_old")
                self.assertEqual(push(197), "gap")
                self.assertEqual(push(196), "duplicate_or_old")
                self.assertEqual(push(198, 60001), "stale")
                for i in range(199, 394):
                    self.assertEqual(push(i), "warmup")
                self.assertEqual(push(394), "ready")
                with self.assertRaises(ValueError):
                    push(395, -1)
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0], 394
                )


class RestartSafety(unittest.TestCase):
    def test_silence_with_separate_observer(self):
        import sqlite3
        from contextlib import closing
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from stream import MAX_DELAY, Feed

        with TemporaryDirectory() as folder:
            path = Path(folder) / "feed.db"
            with (
                closing(sqlite3.connect(path)) as writer,
                closing(sqlite3.connect(path)) as reader,
            ):
                producer = Feed(writer)
                observer = Feed(reader)
                for bar in sample(196):
                    producer.push("BTCUSDT", bar, bar.t + STEP)
                deadline = bar.t + 2 * STEP + MAX_DELAY
                self.assertEqual(observer.tick(deadline)["BTCUSDT"], "ready")
                self.assertEqual(observer.tick(deadline + 1)["BTCUSDT"], "offline")
                self.assertEqual(observer.tick(deadline + 2)["ETHUSDT"], "waiting")
                self.assertEqual(
                    reader.execute("SELECT COUNT(*) FROM outages").fetchone()[0], 1
                )
                self.assertEqual(Feed(writer).tick(deadline)["BTCUSDT"], "offline")
                self.assertEqual(
                    producer.push("BTCUSDT", sample(197)[196], deadline + 3), "stale"
                )
                self.assertEqual(
                    producer.push("BTCUSDT", sample(198)[197], bar.t + 3 * STEP),
                    "warmup",
                )

    def test_halt_and_corrupt_checkpoint(self):
        import sqlite3
        from contextlib import closing

        from e01 import digest
        from recovery import reconcile

        rows = sample()
        rows[1] = rows[1]._replace(mark=55)
        events, metrics = replay(rows, variant="hold")
        metrics["journal_sha256"] = digest(events)
        halt = next(e["id"] for e in events if e["kind"] == "halt")
        with closing(sqlite3.connect(":memory:")) as db:
            state = reconcile(db, "case", events, metrics, halt)
            self.assertTrue(state["halted"])
            self.assertTrue(state["positions"])
            final = reconcile(db, "case", events, metrics)
            self.assertTrue(final["halted"])
            self.assertFalse(final["positions"])
            self.assertEqual(final, reconcile(db, "case", events, metrics))
            with db:
                db.execute("UPDATE books SET state=json_set(state,'$.cash',999)")
            with self.assertRaisesRegex(ValueError, "Checkpoint mismatch"):
                reconcile(db, "case", events, metrics)

    def test_operator_pause_requires_new_history(self):
        import sqlite3
        from contextlib import closing

        from stream import Feed

        with closing(sqlite3.connect(":memory:")) as db:
            feed = Feed(db)
            rows = sample(393)
            for bar in rows[:196]:
                feed.push("ETHUSDT", bar, bar.t + STEP)
            feed.set_paused(True)
            feed = Feed(db)
            feed.set_paused(True)
            self.assertTrue(feed.paused())
            self.assertEqual(
                feed.push("ETHUSDT", rows[196], rows[196].t + STEP), "paused"
            )
            feed.set_paused(False)
            for bar in rows[197:392]:
                self.assertEqual(feed.push("ETHUSDT", bar, bar.t + STEP), "warmup")
            self.assertEqual(feed.push("ETHUSDT", rows[-1], rows[-1].t + STEP), "ready")
            self.assertEqual(
                db.execute("SELECT count(*) FROM feed_controls").fetchone()[0], 2
            )


class OrderSafety(unittest.TestCase):
    def test_timeout_partial_fill_and_failure(self):
        import sqlite3
        from contextlib import closing
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from orders import Orders

        with TemporaryDirectory() as folder:
            path = Path(folder) / "orders.db"
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(Orders(db).plan("id", "BTCUSDT", 10), "submit")
            with closing(sqlite3.connect(path)) as db:
                orders = Orders(db)
                self.assertEqual(orders.plan("id", "BTCUSDT", 10), "lookup")
                self.assertEqual(orders.plan("other", "ETHUSDT", 2), "blocked")
                with self.assertRaises(ValueError):
                    orders.plan("id", "BTCUSDT", 9)
                self.assertEqual(orders.observe("id", 1, 3, 0), [("set_protection", 3)])
                self.assertEqual(orders.observe("id", 1, 3, 0), [])
                self.assertEqual(orders.observe("id", 2, 3, 3), [])
                self.assertEqual(orders.observe("id", 3, 5, 3), [("set_protection", 5)])
                self.assertEqual(
                    orders.observe("id", 4, 5, 3, stop_failed=True),
                    [("cancel_remaining", 5), ("reduce_only_close", 5)],
                )
                self.assertEqual(
                    orders.observe("id", 5, 6, 0, 5, terminal=True),
                    [("reduce_only_close", 1)],
                )
                self.assertEqual(orders.observe("id", 6, 6, 0, 6, terminal=True), [])
                self.assertEqual(Orders(db).plan("other", "ETHUSDT", 2), "blocked")
                self.assertEqual(
                    db.execute(
                        "SELECT count(*) FROM actions WHERE action='submit'"
                    ).fetchone()[0],
                    1,
                )

    def test_new_revision_same_exposure(self):
        import sqlite3
        from contextlib import closing

        from orders import Orders

        with closing(sqlite3.connect(":memory:")) as db:
            orders = Orders(db)
            orders.plan("one", "ETHUSDT", 10)
            self.assertEqual(orders.observe("one", 1, 2, 0), [("set_protection", 2)])
            self.assertEqual(orders.observe("one", 2, 2, 0), [])
            with self.assertRaises(ValueError):
                orders.observe("one", 2, 3, 0)
            self.assertEqual(len(orders.observe("one", 3, 2, 0, stop_failed=True)), 2)
            self.assertEqual(orders.observe("one", 4, 2, 0), [])


class RehearsalTests(unittest.TestCase):
    def test_end_to_end(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from rehearsal import exercise

        rows = sample(260)
        rows[191] = rows[191]._replace(close=95, low=94)
        rows[195] = rows[195]._replace(close=99.5)
        data = {s: rows for s in SYMBOLS}
        rules = {s: (0.01, 0.01, 5, 1000) for s in SYMBOLS}
        with TemporaryDirectory() as folder:
            root = Path(folder)
            normal = exercise(root / "normal", data, rules)
            self.assertEqual(normal["actions"]["submit"], 2)
            self.assertEqual(normal["reasons"]["position_limit"], 1)
            retry = exercise(root / "retry", data, rules, restart=True)
            self.assertEqual(retry["metrics"], normal["metrics"])
            self.assertEqual(retry["lookups"], 1)
            failed = exercise(root / "failure", data, rules, fail_stop=True)
            self.assertEqual(failed["actions"]["cancel_remaining"], 1)
            self.assertEqual(failed["actions"]["reduce_only_close"], 1)
            self.assertEqual(failed["reasons"]["blocked"], 2)
            self.assertTrue(failed["frozen"])
            delayed = exercise(root / "late", data, rules, delay_at=rows[195].t)
            self.assertFalse(delayed["actions"])
            self.assertEqual(delayed["cash"], 200)

    def test_unknown_receipt_blocks_retry(self):
        import sqlite3
        from contextlib import closing

        from rehearsal import PaperExecution

        with closing(sqlite3.connect(":memory:")) as db:
            adapter = PaperExecution(db)
            adapter.orders.plan("BTCUSDT-0", "BTCUSDT", 5)
            with self.assertRaisesRegex(ValueError, "Unconfirmed"):
                adapter.open("BTCUSDT", 0, 5)
            self.assertEqual(
                db.execute("SELECT count(*) FROM actions").fetchone()[0], 1
            )


class OutageTests(unittest.TestCase):
    def test_six_hour_restart(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from outage import exercise

        with TemporaryDirectory() as folder:
            result = exercise(Path(folder) / "orders.db")
        self.assertEqual(result["original_submits"], 1)
        self.assertEqual(result["blocked_attempts"], 24)
        self.assertEqual(result["first_protection"], [("set_protection", 5)])
        self.assertEqual(result["adjustment"], [("set_protection", 7)])

    def test_all_orders_must_be_fresh(self):
        import sqlite3
        from contextlib import closing

        from orders import SNAPSHOT_TTL_MS, Orders

        with closing(sqlite3.connect(":memory:")) as db:
            orders = Orders(db)
            for name in ("BTC", "ETH"):
                orders.plan(name, name, 5, stop_price="90")
                orders.observe(name, 1, 5, 5)
            first = orders.disconnect(100)
            self.assertEqual(first, orders.disconnect(101))
            self.assertEqual(orders.pending(first, 101), ["BTC", "ETH"])
            orders.observe("ETH", 1, 5, 5, recovery=(first, 102))
            self.assertFalse(orders.reconnect(first, 103))
            later = 103 + SNAPSHOT_TTL_MS
            orders.observe("BTC", 1, 5, 5, recovery=(first, later))
            self.assertEqual(orders.pending(first, later), ["ETH"])
            self.assertFalse(orders.reconnect(first, later))
            orders.observe("ETH", 1, 5, 5, recovery=(first, later))
            orders.observe("BTC", 2, 5, 4, 1)
            self.assertFalse(orders.reconnect(first, later))
            orders.observe("BTC", 2, 5, 4, 1, recovery=(first, later))
            snapshot = Snapshot(
                first,
                later,
                True,
                (("ETH", 5), ("BTC", 4)),
                (("ETH", "ETH", -5, "90", True), ("BTC", "BTC", -4, "90", True)),
                (),
            )
            self.assertTrue(orders.reconnect(first, later, snapshot))
            second = orders.disconnect(later + 1)
            with self.assertRaises(ValueError):
                orders.observe("ETH", 1, 5, 5, recovery=(first, later + 2))
            with self.assertRaises(ValueError):
                orders.observe("ETH", 1, 5, 5, recovery=(second, later))
            self.assertEqual(orders.pending(second, later + 2), ["BTC", "ETH"])

    def test_no_fill_and_unconfirmed_stop(self):
        import sqlite3
        from contextlib import closing

        from orders import Orders

        with closing(sqlite3.connect(":memory:")) as db:
            orders = Orders(db)
            orders.plan("a", "BTC", 3)
            generation = orders.disconnect(0)
            orders.observe("a", 1, 0, 0, recovery=(generation, 1))
            self.assertFalse(orders.reconnect(generation, 2))
            orders.observe("a", 2, 0, 0, terminal=True, recovery=(generation, 3))
            self.assertTrue(
                orders.reconnect(
                    generation, 4, Snapshot(generation, 4, True, (), (), ())
                )
            )
            orders.plan("b", "ETH", 2)
            generation = orders.disconnect(5)
            orders.observe("b", 1, 2, 0, stop_failed=True, recovery=(generation, 6))
            orders.observe("b", 2, 2, 0, 2, recovery=(generation, 7))
            self.assertFalse(orders.reconnect(generation, 8))
            self.assertEqual(orders.plan("c", "SOL", 5), "blocked")


class AccountInventoryTests(unittest.TestCase):
    def test_short_position_and_restart(self):
        import sqlite3
        from contextlib import closing
        from dataclasses import replace
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from orders import Orders

        with TemporaryDirectory() as folder:
            path = Path(folder) / "reconcile.db"
            with closing(sqlite3.connect(path)) as db:
                orders = Orders(db)
                orders.plan("a", "ETH", 5, side=-1, stop_price="110")
                orders.observe("a", 1, 5, 5)
                generation = orders.disconnect(10)
                orders.observe("a", 1, 5, 5, recovery=(generation, 11))
                good = Snapshot(
                    generation,
                    15,
                    True,
                    (("ETH", -5),),
                    (("a", "ETH", 5, "110.00", True),),
                    (),
                )
                for bad in (
                    None,
                    replace(good, complete=False),
                    replace(good, generation=99),
                    replace(good, captured_ms=10),
                    replace(good, captured_ms=16),
                    replace(good, positions=()),
                    replace(good, positions=(("ETH", -4),)),
                    replace(good, positions=good.positions * 2),
                    replace(good, stops=good.stops * 2),
                    replace(good, stops=(("a", "ETH", -5, "110.00", True),)),
                    replace(good, stops=(("a", "ETH", 4, "110.00", True),)),
                    replace(good, stops=(("b", "ETH", 5, "110.00", True),)),
                    replace(good, open_entries=("unknown",)),
                ):
                    self.assertFalse(orders.reconnect(generation, 15, bad))
            with closing(sqlite3.connect(path)) as db:
                orders = Orders(db)
                self.assertEqual(orders.plan("b", "BTC", 1), "blocked")
                self.assertFalse(
                    orders.reconnect(generation, 16, replace(good, captured_ms=14))
                )
                self.assertTrue(
                    orders.reconnect(generation, 16, replace(good, captured_ms=16))
                )
                self.assertEqual(orders.plan("b", "BTC", 1), "submit")

    def test_empty_book_requires_complete_snapshot(self):
        import sqlite3
        from contextlib import closing

        from orders import Orders

        with closing(sqlite3.connect(":memory:")) as db:
            orders = Orders(db)
            g = orders.disconnect(0)
            self.assertFalse(orders.reconnect(g, 1))
            self.assertFalse(
                orders.reconnect(g, 2, Snapshot(g, 2, True, (("BTC", 1),), (), ()))
            )
            self.assertFalse(
                orders.reconnect(g, 70000, Snapshot(g, 3, True, (), (), ()))
            )
            self.assertTrue(
                orders.reconnect(g, 70001, Snapshot(g, 70001, True, (), (), ()))
            )

    def test_legacy_direction_is_unknown(self):
        import sqlite3
        from contextlib import closing

        from orders import Orders

        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("""CREATE TABLE intents(client_id TEXT PRIMARY KEY, symbol TEXT,lots INTEGER,
                    revision INTEGER, filled INTEGER, protected INTEGER,closed INTEGER,terminal INTEGER,frozen INTEGER)""")
            db.execute("INSERT INTO intents VALUES ('a','BTC',1,1,1,1,0,1,0)")
            orders = Orders(db)
            g = orders.disconnect(0)
            orders.observe("a", 1, 1, 1, recovery=(g, 1))
            self.assertFalse(
                orders.reconnect(
                    g, 2, Snapshot(g, 2, True, (("BTC", 1),), (("a", "BTC", -1),), ())
                )
            )
            orders.observe("a", 2, 1, 0, 1, recovery=(g, 3))
            self.assertTrue(orders.reconnect(g, 4, Snapshot(g, 4, True, (), (), ())))


class PagedProtection(unittest.TestCase):
    def test_broken_chains(self):
        from dataclasses import replace

        from inventory import Page, assemble

        first = Page(1, 10, "s", None, "p2", (("ETH", 5),), (), ())
        last = Page(1, 10, "s", "p2", None, (), (("a", "ETH", -5, "10", True),), ())
        self.assertFalse(assemble([first]).complete)
        self.assertTrue(assemble([first, last]).complete)
        for pages in (
            [],
            [last],
            [first, first],
            [first, last, last],
            [first, replace(last, snapshot_id="other")],
            [first, replace(last, captured_ms=11)],
            [first, replace(last, generation=2)],
            [first, replace(last, cursor="p3")],
        ):
            with self.assertRaises(ValueError):
                assemble(pages)

    def test_exact_price_and_flag(self):
        import sqlite3
        from contextlib import closing

        from orders import Orders

        with closing(sqlite3.connect(":memory:")) as db:
            orders = Orders(db)
            orders.plan("a", "BTC", 3, stop_price="123.400")
            with self.assertRaises(ValueError):
                orders.plan("a", "BTC", 3, stop_price="123.401")
            g = orders.disconnect(1)
            orders.observe("a", 1, 3, 3, recovery=(g, 2))
            for price, flag in (
                ("123.400000000000001", True),
                ("NaN", True),
                ("123.40", 1),
                ("123.4", False),
                ("-1", True),
            ):
                self.assertFalse(
                    orders.reconnect(
                        g,
                        3,
                        Snapshot(
                            g,
                            3,
                            True,
                            (("BTC", 3),),
                            (("a", "BTC", -3, price, flag),),
                            (),
                        ),
                    )
                )
            self.assertTrue(
                orders.reconnect(
                    g,
                    4,
                    Snapshot(
                        g,
                        4,
                        True,
                        (("BTC", 3),),
                        (("a", "BTC", -3, "123.4", True),),
                        (),
                    ),
                )
            )
