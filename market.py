"""Bybit V5 public linear contracts, UTC milliseconds. No private endpoints."""

import hashlib
import json
import math
import random
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlencode
from urllib.request import urlopen

SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
STEP = 900_000
START = 1735689600000  # 2025-01-01 UTC
END = 1767225600000
INTERVAL = 32 * STEP


class Bar(NamedTuple):
    t: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    mark: float
    mark_high: float
    mark_low: float
    mark_close: float
    funding: float | None


def request(endpoint, **params):
    url = (
        "https://api.bybit.com/v5/market/"
        + endpoint
        + "?"
        + urlencode(dict(category="linear", **params))
    )
    cache = Path("data/raw") / (hashlib.sha256(url.encode()).hexdigest() + ".json")
    if cache.exists():
        return json.loads(cache.read_text())["response"]["result"]
    with urlopen(url, timeout=25) as response:
        payload = json.load(response)
    if payload["retCode"] or not payload["result"]["list"]:
        raise ValueError(f"{url}: {payload['retMsg']} or empty result")
    cache.parent.mkdir(parents=True, exist_ok=True)
    temp = cache.with_suffix(".tmp")
    temp.write_text(
        json.dumps(
            {
                "url": url,
                "received": datetime.now(UTC).isoformat(),
                "response": payload,
            }
        )
    )
    temp.replace(cache)
    time.sleep(0.15)
    return payload["result"]


def candles(symbol, endpoint):
    result = {}
    for start in range(START, END, 1000 * STEP):
        end = min(start + 1000 * STEP, END)
        page = request(
            endpoint, symbol=symbol, interval=15, start=start, end=end - 1, limit=1000
        )
        if page["symbol"] != symbol:
            raise ValueError("Wrong contract")
        for row in page["list"]:
            t = int(row[0])
            if not start <= t < end or t in result:
                raise ValueError(f"{symbol} duplicate/outside window {t}")
            result[t] = list(map(float, row[1:]))
    if set(result) != set(range(START, END, STEP)):
        raise ValueError(f"{symbol}: invalid {endpoint} grid ({len(result)} bars)")
    return result


def download(symbol):
    info = request("instruments-info", symbol=symbol)["list"][0]
    if (
        info["contractType"],
        info["settleCoin"],
        info["symbol"],
        int(info["fundingInterval"]),
    ) != ("LinearPerpetual", "USDT", symbol, 480):
        raise ValueError("Unsupported contract or funding interval")
    lot = info["lotSizeFilter"]
    rules = [
        float(lot[k])
        for k in ("qtyStep", "minOrderQty", "minNotionalValue", "maxMktOrderQty")
    ]
    prices = candles(symbol, "kline")
    marks = candles(symbol, "mark-price-kline")
    rates = {}
    for start in range(START, END, 180 * INTERVAL):
        end = min(start + 180 * INTERVAL, END)
        for row in request(
            "funding/history",
            symbol=symbol,
            startTime=start,
            endTime=end - 1,
            limit=200,
        )["list"]:
            t = int(row["fundingRateTimestamp"])
            if row["symbol"] != symbol or t in rates or not start <= t < end:
                raise ValueError(f"Bad funding record {t}")
            rates[t] = float(row["fundingRate"])
    if set(rates) != set(range(START, END, INTERVAL)):
        raise ValueError(f"{symbol}: funding grid changed or incomplete")
    return rules, [
        Bar(t, *prices[t][:5], *marks[t], rates.get(t)) for t in range(START, END, STEP)
    ]


def synthetic(symbol):
    index = SYMBOLS.index(symbol)
    rng = random.Random(420 + index)
    price = (90000, 3000, 150)[index]
    step = (0.001, 0.01, 0.1)[index]
    bars = []
    for t in range(START, END, STEP):
        close = price * math.exp(rng.gauss(0, 0.004))
        high = max(price, close) * (1 + rng.random() * 0.003)
        low = min(price, close) * (1 - rng.random() * 0.003)
        bars.append(
            Bar(
                t,
                price,
                high,
                low,
                close,
                rng.random() * 100,
                price,
                high,
                low,
                close,
                0.0001 if t % INTERVAL == 0 else None,
            )
        )
        price = close
    return [step, step, 5, 10000], bars


def validate(symbol, rules, bars, start=None, end=None):
    start = START if start is None else start
    end = END if end is None else end
    if len(rules) != 4 or not all(math.isfinite(x) and x > 0 for x in rules):
        raise ValueError("Invalid lot rules")
    if len(bars) != (end - start) // STEP:
        raise ValueError(f"{symbol}: incomplete year")
    for i, b in enumerate(bars):
        valid = (
            b.t == start + i * STEP
            and b.volume >= 0
            and (b.funding is not None) == (b.t % INTERVAL == 0)
            and all(math.isfinite(x) for x in b if x is not None)
        )
        for o, h, l, c in (b[1:5], b[6:10]):
            valid &= 0 < l <= min(o, c) <= max(o, c) <= h
        if not valid:
            raise ValueError(f"{symbol}: invalid bar or funding at {i}")
