"""Normalized one-way demo account. Quantities are signed integer lot counts."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


def trigger(value):
    if type(value) not in (str, int, float, Decimal):
        raise ValueError("Invalid stop price")
    try:
        price = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Invalid stop price") from exc
    if not price.is_finite() or price <= 0:
        raise ValueError("Invalid stop price")
    return price


@dataclass(frozen=True)
class Page:
    generation: int
    captured_ms: int
    snapshot_id: str
    cursor: str | None
    next_cursor: str | None
    positions: tuple
    stops: tuple
    open_entries: tuple


@dataclass(frozen=True)
class Snapshot:
    generation: int
    captured_ms: int
    complete: bool
    positions: tuple[tuple[str, int], ...]
    # protective order: originating client ID, instrument, signed closing lots
    stops: tuple[tuple[str, str, int, str, bool], ...]
    # All entry orders must have settled before recovery.
    open_entries: tuple[str, ...]


def assemble(pages):
    """Require one complete, ordered cursor chain from one account snapshot."""
    if not pages:
        raise ValueError("Empty page sequence")
    first = pages[0]
    identity = (first.generation, first.captured_ms, first.snapshot_id)
    expected = None
    seen = set()
    positions, stops, entries = [], [], []
    for page in pages:
        if (
            not isinstance(page.snapshot_id, str)
            or not page.snapshot_id
            or (page.generation, page.captured_ms, page.snapshot_id) != identity
        ):
            raise ValueError("Mixed snapshots")
        if page.cursor != expected or page.cursor in seen:
            raise ValueError("Missing or repeated cursor")
        seen.add(page.cursor)
        expected = page.next_cursor
        if expected is not None and (not isinstance(expected, str) or not expected):
            raise ValueError("Invalid cursor")
        for target, items in (
            (positions, page.positions),
            (stops, page.stops),
            (entries, page.open_entries),
        ):
            if not isinstance(items, tuple):
                raise TypeError("Incomplete page")
            target.extend(items)
    return Snapshot(
        first.generation,
        first.captured_ms,
        expected is None,
        tuple(positions),
        tuple(stops),
        tuple(entries),
    )


def compare(db, snapshot, generation, now, ttl):
    if snapshot is None:
        return ["snapshot_missing"]
    if snapshot.complete is not True or not all(
        isinstance(items, tuple)
        for items in (snapshot.open_entries, snapshot.stops, snapshot.positions)
    ):
        return ["partial_snapshot"]
    if snapshot.generation != generation or type(snapshot.generation) is not int:
        return ["wrong_generation"]
    latest = db.execute(
        """SELECT MAX(stamp) FROM (
        SELECT lost_ms AS stamp FROM outages_orders WHERE generation=?
        UNION ALL SELECT checked_ms FROM pending_checks WHERE generation=?
        UNION ALL SELECT captured_ms FROM account_checks WHERE generation=?
        )""",
        (generation,) * 3,
    ).fetchone()[0]
    if (
        type(snapshot.captured_ms) is not int
        or not max(latest, now - ttl) <= snapshot.captured_ms <= now
    ):
        return ["stale_snapshot"]
    issues = []
    if snapshot.open_entries:
        issues.append("unsettled_entries")
    expected_positions = {}
    expected_stops = {}
    for client, symbol, side, live, protected, price in db.execute(
        "SELECT client_id,symbol,side,filled-closed,protected,stop_price FROM intents WHERE filled>closed OR protected>0"
    ):
        if side not in (-1, 1) or symbol in expected_positions:
            return ["ambiguous_local_position"]
        expected_positions[symbol] = side * live
        if price is None:
            return ["unknown_local_stop_price"]
        try:
            expected_stops[client] = (symbol, -side * protected, trigger(price))
        except ValueError:
            return ["invalid_local_stop_price"]
    positions = {}
    for item in snapshot.positions:
        if (
            not isinstance(item, tuple)
            or len(item) != 2
            or not isinstance(item[0], str)
        ):
            return ["invalid_position"]
        symbol, lots = item
        if symbol in positions or type(lots) is not int or not lots:
            return ["invalid_position"]
        positions[symbol] = lots
    stops = {}
    for item in snapshot.stops:
        if not isinstance(item, tuple) or len(item) != 5:
            return ["incomplete_stop"]
        client, symbol, lots, raw_price, reduce_only = item
        if not isinstance(client, str) or not isinstance(symbol, str):
            return ["invalid_stop"]
        if reduce_only is not True:
            return [f"not_reduce_only:{client}"]
        try:
            price = trigger(raw_price)
        except ValueError:
            return [f"invalid_stop_price:{client}"]
        if client in expected_stops and price != expected_stops[client][2]:
            issues.append(f"wrong_trigger:{client}")
        if client in stops or type(lots) is not int or not lots:
            return ["invalid_stop"]
        stops[client] = (symbol, lots, price)
    for label, local, remote in (
        ("position", expected_positions, positions),
        ("stop", expected_stops, stops),
    ):
        for key in sorted(local.keys() | remote.keys()):
            if key not in local:
                issues.append(f"unknown_{label}:{key}")
            elif key not in remote:
                issues.append(f"missing_{label}:{key}")
            elif local[key] != remote[key]:
                issues.append(f"mismatched_{label}:{key}")
    return issues
