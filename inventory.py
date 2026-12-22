"""Normalized one-way demo account. Quantities are signed integer lot counts."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Snapshot:
    generation: int
    captured_ms: int
    complete: bool
    positions: tuple[tuple[str, int], ...]
    # protective order: originating client ID, instrument, signed closing lots
    stops: tuple[tuple[str, str, int], ...]
    # All entry orders must have settled before recovery.
    open_entries: tuple[str, ...]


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
    for client, symbol, side, live, protected in db.execute(
        "SELECT client_id,symbol,side,filled-closed,protected FROM intents WHERE filled>closed OR protected>0"
    ):
        if side not in (-1, 1) or symbol in expected_positions:
            return ["ambiguous_local_position"]
        expected_positions[symbol] = side * live
        expected_stops[client] = (symbol, -side * protected)
    positions = {}
    for symbol, lots in snapshot.positions:
        if symbol in positions or type(lots) is not int or not lots:
            return ["invalid_position"]
        positions[symbol] = lots
    stops = {}
    for client, symbol, lots in snapshot.stops:
        if client in stops or type(lots) is not int or not lots:
            return ["invalid_stop"]
        stops[client] = (symbol, lots)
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
