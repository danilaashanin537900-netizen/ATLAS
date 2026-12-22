"""Probe the exact first E01 windows on OKX before downloading any series."""

import json
from urllib.parse import urlencode
from urllib.request import urlopen

from market import START, STEP, SYMBOLS


def fetch(endpoint, **params):
    url = f"https://www.okx.com/api/v5/{endpoint}?{urlencode(params)}"
    with urlopen(url, timeout=20) as response:
        payload = json.load(response)
    if payload["code"] != "0":
        raise ValueError(payload["msg"])
    return payload["data"]


def probe(symbol):
    instrument = symbol.removesuffix("USDT") + "-USDT-SWAP"
    contracts = fetch("public/instruments", instType="SWAP", instId=instrument)
    if not any(
        row["instId"] == instrument
        and row["ctType"] == "linear"
        and row["settleCcy"] == "USDT"
        for row in contracts
    ):
        raise ValueError(f"{instrument}: missing linear USDT contract")
    window = {
        "instId": instrument,
        "before": START - 1,
        "after": START + STEP,
        "limit": 1,
    }
    missing = []
    for endpoint in ("market/history-candles", "market/history-mark-price-candles"):
        rows = fetch(endpoint, bar="15m", **window)
        if not rows or int(rows[0][0]) != START or rows[0][-1] != "1":
            missing.append(endpoint)
    rates = fetch("public/funding-rate-history", **window)
    if not any(
        row["instId"] == instrument
        and int(row["fundingTime"]) == START
        and row.get("realizedRate")
        for row in rates
    ):
        missing.append("realized funding")
    return missing


if __name__ == "__main__":
    failed = False
    for symbol in SYMBOLS:
        try:
            missing = probe(symbol)
            print(
                symbol,
                "2025-01-01 00:00 UTC",
                "missing " + ", ".join(missing) if missing else "OK",
            )
            failed |= bool(missing)
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            raise SystemExit(f"{symbol}: {exc}") from exc
    raise SystemExit(int(failed))
