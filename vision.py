"""Public Binance USD-M monthly archives. No account or API keys."""

import csv
import hashlib
import io
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

from market import INTERVAL, STEP, SYMBOLS, Bar

ROOT = "https://data.binance.vision/data/futures/um"
KINDS = ("klines", "markPriceKlines", "fundingRate")
# Explicit E01 sizing assumptions, expressed in base currency and USDT.
RULES = {
    "BTCUSDT": [0.001, 0.001, 100, 100],
    "ETHUSDT": [0.001, 0.001, 20, 1000],
    "SOLUSDT": [0.01, 0.01, 5, 10000],
}


def fetch(url):
    for attempt in range(3):
        try:
            with urlopen(url, timeout=30) as response:
                return response.read()
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2**attempt)


def month(args):
    symbol, kind, year, number = args
    funding = kind == "fundingRate"
    tag = kind if funding else "15m"
    filename = f"{symbol}-{tag}-{year}-{number:02}.zip"
    directory = Path("data/vision") / kind
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / filename
    checksum = file.with_suffix(".zip.CHECKSUM")
    url = f"{ROOT}/monthly/{kind}/{symbol}/" + ("" if funding else "15m/") + filename
    return kind, read_rows(file, checksum, url)


def read_rows(file, checksum, url):
    filename = file.name
    sums = checksum.read_bytes() if checksum.exists() else fetch(url + ".CHECKSUM")
    content = file.read_bytes() if file.exists() else fetch(url)
    if hashlib.sha256(content).hexdigest() != sums.decode().split()[0]:
        raise ValueError(f"{filename}: SHA-256 mismatch")
    if not file.exists():
        file.write_bytes(content)
        file.with_suffix(".received").write_text(datetime.now(UTC).isoformat())
    if not checksum.exists():
        checksum.write_bytes(sums)
    with ZipFile(io.BytesIO(content)) as archive:
        raw = archive.read(filename.replace(".zip", ".csv")).decode()
    return list(csv.reader(raw.splitlines()))[1:]


def history(symbol, year=2025, last_month=12):
    start = int(datetime(year, 1, 1, tzinfo=UTC).timestamp()) * 1000
    end = (
        int(
            datetime(
                year + (last_month == 12), last_month % 12 + 1, 1, tzinfo=UTC
            ).timestamp()
        )
        * 1000
    )
    data = {kind: {} for kind in KINDS}
    with ThreadPoolExecutor(4) as pool:
        for kind, rows in pool.map(
            month,
            [(symbol, k, year, m) for k in KINDS for m in range(1, last_month + 1)],
        ):
            for row in rows:
                t = int(row[0])
                if kind == "fundingRate":
                    if int(row[1]) != 8 or t % INTERVAL > 60000:
                        raise ValueError(f"{symbol} unexpected settlement {row}")
                    t -= t % INTERVAL
                    values = float(row[2])
                else:
                    if int(row[6]) != t + STEP - 1:
                        raise ValueError(f"{symbol} invalid close timestamp {t}")
                    values = list(map(float, row[1 : 6 if kind == "klines" else 5]))
                if t in data[kind] or not start <= t < end:
                    raise ValueError(f"{symbol} {kind} duplicate or out of range {t}")
                data[kind][t] = values
    # Some monthly mark archives omit a day present in the official daily series.
    marks = data["markPriceKlines"]
    missing = set(range(start, end, STEP)) - marks.keys()
    for day in sorted({datetime.fromtimestamp(t / 1000, UTC).date() for t in missing}):
        filename = f"{symbol}-15m-{day.isoformat()}.zip"
        file = Path("data/vision/markPriceKlines") / filename
        url = f"{ROOT}/daily/markPriceKlines/{symbol}/15m/{filename}"
        for row in read_rows(file, file.with_suffix(".zip.CHECKSUM"), url):
            t = int(row[0])
            prices = list(map(float, row[1:5]))
            if (
                datetime.fromtimestamp(t / 1000, UTC).date() != day
                or int(row[6]) != t + STEP - 1
            ):
                raise ValueError(f"{symbol} invalid daily mark timestamp {t}")
            if t in marks and marks[t] != prices:
                raise ValueError(f"{symbol} conflicting daily mark {t}")
            marks[t] = prices
    for kind, records in data.items():
        expected = set(range(start, end, INTERVAL if kind == "fundingRate" else STEP))
        if expected != set(records):
            raise ValueError(
                f"{symbol} {kind} grid mismatch: {len(expected ^ set(records))}"
            )
    return RULES[symbol], [
        Bar(
            t,
            *data["klines"][t],
            *data["markPriceKlines"][t],
            data["fundingRate"].get(t),
        )
        for t in range(start, end, STEP)
    ]


if __name__ == "__main__":
    from market import validate

    for symbol in SYMBOLS:
        rules, bars = history(symbol)
        validate(symbol, rules, bars)
        print(symbol, len(bars), flush=True)
