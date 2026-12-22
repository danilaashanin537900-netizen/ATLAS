"""Portable E01 datasets. Never extract files or run code from an archive."""

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from market import END, START, STEP, SYMBOLS, Bar, download, validate

FORMAT = "atlas-bybit-v1"


def export(path, loader=download):
    manifest = {
        "format": FORMAT,
        "start": START,
        "end": END,
        "step": STEP,
        "assets": {},
    }
    with path.open("xb") as file:
        try:
            with ZipFile(file, "w", compression=ZIP_DEFLATED) as bundle:
                for symbol in SYMBOLS:
                    rules, bars = loader(symbol)
                    validate(symbol, rules, bars)
                    payload = json.dumps(bars, allow_nan=False).encode()
                    bundle.writestr(symbol + ".json", payload)
                    manifest["assets"][symbol] = {
                        "rules": rules,
                        "sha256": hashlib.sha256(payload).hexdigest(),
                    }
                bundle.writestr("manifest.json", json.dumps(manifest))
        except BaseException:
            path.unlink()
            raise


def read_asset(path, symbol):
    with ZipFile(path) as bundle:
        names = ["manifest.json", *(s + ".json" for s in SYMBOLS)]
        if sorted(bundle.namelist()) != sorted(names):
            raise ValueError("Unexpected archive contents")
        for file in bundle.infolist():
            limit = 16384 if file.filename == "manifest.json" else 32 * 1024**2
            if file.file_size > limit or file.flag_bits & 1:
                raise ValueError("Oversized or encrypted data")
        info = json.loads(bundle.read("manifest.json"))
        if (info["format"], info["start"], info["end"], info["step"]) != (
            FORMAT,
            START,
            END,
            STEP,
        ) or set(info["assets"]) != set(SYMBOLS):
            raise ValueError("Wrong venue, period, grid or symbol set")
        spec = info["assets"][symbol]
        content = bundle.read(symbol + ".json")
        if hashlib.sha256(content).hexdigest() != spec["sha256"]:
            raise ValueError(f"{symbol}: checksum mismatch")
        rules = spec["rules"]
        bars = [Bar(*row) for row in json.loads(content)]
        validate(symbol, rules, bars)
        return rules, bars


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Export validated public Bybit history for E01"
    )
    parser.add_argument("output", type=Path)
    try:
        export(parser.parse_args().output)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        parser.error(str(error))
