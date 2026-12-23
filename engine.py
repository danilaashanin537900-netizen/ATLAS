"""E01 v1. Positions have signed quantity. Cash and P&L in USDT."""

from dataclasses import dataclass
from datetime import UTC, datetime
from math import floor
from statistics import mean

from market import STEP

FEE = 0.00055
HALF_SPREAD = 0.0001
SLIPPAGE = 0.0002
MMR = 0.005


@dataclass
class Position:
    qty: float
    entry: float
    stop: float
    target: float
    risk: float
    opened: int
    fees: float
    funding: float = 0


def signal(history, volume_filter=False):
    """Only receives the 21 most recent completed bars."""
    if len(history) < 21:
        return None
    prev, last = history[:-1], history[-1]
    if volume_filter and last.volume <= mean(b.volume for b in prev):
        return None
    if last.close > max(b.high for b in prev):
        side = 1
    elif last.close < min(b.low for b in prev):
        side = -1
    else:
        return None
    atr = mean(
        max(b.high, a.close) - min(b.low, a.close)
        for a, b in zip(history[-15:-1], history[-14:])
    )
    return side, 1.5 * atr


def filter_passes(variant, history, side, distance=None):
    last = history[-1]
    if variant == "cost_gate":
        round_trip_fraction = 2 * (FEE + HALF_SPREAD + SLIPPAGE)
        return 2 * distance >= 10 * last.close * round_trip_fraction
    if variant == "volume":
        return last.volume > mean(b.volume for b in history[-21:-1])
    if variant == "trend":
        hours = [b.close for b in history if (b.t + STEP) % (4 * STEP) == 0]
        return len(hours) >= 20 and side * (hours[-1] - mean(hours[-20:])) > 0
    if variant == "funding":
        rate = next(
            (b.funding for b in reversed(history) if b.funding is not None), None
        )
        return rate is not None and side * rate <= 0
    if variant == "volatility":
        ranges = [(b.high - b.low) / b.open for b in history]
        return len(ranges) >= 64 and mean(ranges[-16:]) <= mean(ranges[-64:])
    if variant != "base":
        raise ValueError(variant)
    return True


def exit_price(pos, bar):
    long = pos.qty > 0
    # Isolated 2x, simplified maintenance on current mark notional.
    liquidation = pos.entry * (0.5 / (1 - MMR) if long else 1.5 / (1 + MMR))
    if bar.mark_low <= liquidation if long else bar.mark_high >= liquidation:
        return "liquidation", (min if long else max)(bar.mark, liquidation)
    if pos.stop:
        if bar.low <= pos.stop if long else bar.high >= pos.stop:
            return "stop", (min if long else max)(bar.open, pos.stop)
        if bar.high >= pos.target if long else bar.low <= pos.target:
            return "target", pos.target
    return None


def simulate(
    series,
    rules,
    initial,
    variant="base",
    slip=SLIPPAGE,
    *,
    selector=None,
    max_bars=16,
    entry_rule=None,
    execution=None,
):
    if type(max_bars) is not int or max_bars <= 0:
        raise ValueError("max_bars must be a positive integer")
    cash = peak = daily = weekly = initial
    positions = {}
    events = []
    drawdown = fees = funding = friction = exposure = 0
    blocked = warned = day_stop = week_stop = False
    clock = next(iter(series.values()))

    def log(kind, symbol, **details):
        events.append(
            dict(id=len(events) + 1, bar_utc=t, kind=kind, symbol=symbol, **details)
        )

    def close(symbol, price, reason):
        nonlocal cash, fees, friction
        p = positions.pop(symbol)
        if execution is not None:
            execution.close(symbol, p.opened)
        fill = price * (1 - (HALF_SPREAD + slip) * (1 if p.qty > 0 else -1))
        fee = abs(p.qty) * fill * FEE
        gross = p.qty * (fill - p.entry)
        cash += gross - fee
        fees += fee
        friction += abs(p.qty * (price - fill))
        log(
            "exit",
            symbol,
            reason=reason,
            fill=fill,
            fee=fee,
            opened=p.opened,
            net=gross - fee - p.fees + p.funding,
            funding=p.funding,
        )

    def check(field):
        nonlocal peak, drawdown, blocked, warned, day_stop, week_stop
        equity = cash + sum(
            p.qty * (getattr(current[s], field) - p.entry) for s, p in positions.items()
        )
        peak = max(peak, equity)
        dd = 1 - equity / peak
        drawdown = max(drawdown, dd)
        day_stop |= equity <= daily * 0.985
        week_stop |= equity <= weekly * 0.96
        if dd >= 0.10 and not warned:
            log("warning", "*", drawdown=dd)
            warned = True
        if dd >= 0.20 and not blocked:
            blocked = True
            log("halt", "*", drawdown=dd)
            for s in list(positions):
                close(s, getattr(current[s], field), "halt")
            drawdown = max(drawdown, 1 - cash / peak)
            return cash
        return equity

    equity = initial
    for i, bar in enumerate(clock):
        t = bar.t
        current = {s: rows[i] for s, rows in series.items()}
        if execution is not None and i:
            execution.advance({s: rows[i - 1] for s, rows in series.items()})
        if t % 86400000 == 0:
            daily, day_stop = equity, False
            if datetime.fromtimestamp(t / 1000, UTC).weekday() == 0:
                weekly, week_stop = equity, False
        for s, p in positions.items():
            b = current[s]
            if b.funding is not None:
                payment = -p.qty * b.mark * b.funding
                cash += payment
                funding += payment
                p.funding += payment
                log("funding", s, amount=payment)
        equity = check("mark")
        if blocked:
            break
        for s, rows in series.items():
            if s in positions or variant == "flat":
                continue
            if variant == "hold":
                if i or s == "SOLUSDT":
                    continue
                side, distance = 1, 0
            else:
                if entry_rule is None:
                    setup = signal(rows[max(0, i - 21) : i])
                else:
                    setup = entry_rule(rows[max(0, i - 196) : i])
                if (
                    setup
                    and execution is not None
                    and not execution.allows(s, t, setup[0])
                ):
                    log("reject", s, reason="feed", side=setup[0])
                    continue
                if not setup:
                    continue
                side, distance = setup
                if selector is not None and not selector(
                    side, distance / rows[i - 1].close
                ):
                    log("reject", s, reason="model", side=side, distance=distance)
                    continue
                if not filter_passes(variant, rows[max(0, i - 83) : i], side, distance):
                    log("reject", s, reason=variant, side=side, distance=distance)
                    continue
            price = rows[i].open
            entry = price * (1 + side * (HALF_SPREAD + slip))
            step, minimum, notional, maximum = rules[s]
            stop = entry - side * distance
            loss = distance + (entry + stop) * (FEE + HALF_SPREAD + slip)
            used = sum(p.risk for p in positions.values())
            margin = sum(abs(p.qty) * p.entry for p in positions.values())
            available = max(0, 2 * equity - margin) / (1 + 2 * FEE)
            budget = max(0, min(0.005 * equity, 0.01 * equity - used))
            size = initial * 0.5 / entry if variant == "hold" else budget / loss
            qty = floor(min(size, available / entry, maximum) / step) * step
            reason = None
            if day_stop or week_stop:
                reason = "daily" if day_stop else "weekly"
            elif len(positions) >= 2:
                reason = "position_limit"
            elif qty < minimum or qty * entry < notional or stop <= 0:
                reason = "size"
            context = {
                "side": side,
                "distance": distance,
                "quote": price,
                "equity": equity,
            }
            if reason:
                log("reject", s, reason=reason, **context)
                continue
            failed = False
            if execution is not None:
                lots = round(qty / step)
                filled, failed = execution.open(s, t, lots, side, stop_price=stop)
                if not filled:
                    log("reject", s, reason="blocked", **context)
                    continue
                if not 0 < filled <= lots:
                    raise ValueError("Invalid execution quantity")
                qty = filled * step
            fee = qty * entry * FEE
            fees += fee
            friction += qty * abs(entry - price)
            cash -= fee
            p = Position(
                side * qty,
                entry,
                stop if distance else 0,
                entry + side * 2 * distance,
                qty * loss,
                t,
                fee,
            )
            positions[s] = p
            log(
                "entry",
                s,
                qty=p.qty,
                fill=entry,
                fee=fee,
                stop=p.stop,
                target=p.target,
                risk=p.risk,
                **context,
            )
            if failed:
                close(s, price, "protection_failed")
            equity = check("mark")
            if blocked:
                break
        if blocked:
            break
        exposure += (
            sum(abs(p.qty) * current[s].mark for s, p in positions.items()) / initial
        )
        for s, p in list(positions.items()):
            b = current[s]
            hit = exit_price(p, b)
            if hit:
                close(s, hit[1], hit[0])
            elif t + STEP - p.opened >= max_bars * STEP and variant != "hold":
                close(s, b.close, "timeout")
            elif i == len(clock) - 1:
                close(s, b.close, "end")
        equity = check("mark_close")
        if blocked:
            break
    return events, {
        "net": cash - initial,
        "fees": fees,
        "funding": funding,
        "execution_cost": friction,
        "max_dd": drawdown,
        "halted": blocked,
        "mean_exposure": exposure / len(clock),
    }
