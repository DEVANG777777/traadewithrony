"""Nifty 50 9-EMA Cross + Volume (> prev 2 candles) + 3-OTM Option Chain OI Sum (1:2 RR) Signal Engine.

Exact Strategy Rules:
- LONG:
    * Green candle (close > open) crosses 9 EMA from below to above (open < ema9 and close > ema9)
    * Candle volume > BOTH previous 2 candles' volumes (same trading day)
    * RSI(14) > 50
    * Nifty Option Chain 3 OTM Put OI Sum > 3 OTM Call OI Sum
    * Entry = close, SL = low - 5 pts, Target = Entry + 2 * (Entry - SL)
- SHORT:
    * Red candle (close < open) crosses 9 EMA from above to below (open > ema9 and close < ema9)
    * Candle volume > BOTH previous 2 candles' volumes (same trading day)
    * RSI(14) < 50
    * Nifty Option Chain 3 OTM Call OI Sum > 3 OTM Put OI Sum
    * Entry = close, SL = high + 5 pts, Target = Entry - 2 * (SL - Entry)
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from app.indicators import compute_ema, compute_rsi

IST = timezone(timedelta(hours=5, minutes=30))


def _empty_signals(
    timeframe: str,
    oi_status: Optional[Dict] = None,
    view_dir: str = "auto",
    view_target: Optional[float] = None,
) -> Dict:
    v_dir = "up" if str(view_dir).lower() == "up" else ("down" if str(view_dir).lower() == "down" else "auto")
    v_tgt = round(float(view_target), 2) if (view_target and float(view_target) > 0) else None
    return {
        "timeframe": timeframe,
        "signals": [],
        "active_trade": None,
        "forming_signal": None,
        "latest_signal": None,
        "view": {"dir": v_dir, "target": v_tgt, "reached": False},
        "stats": {
            "total": 0,
            "wins": 0,
            "losses": 0,
            "targets": 0,
            "sls": 0,
            "eods": 0,
            "active": 0,
            "win_rate": 0.0,
            "net_pts": 0.0,
            "today_date": "",
            "today_trades": 0,
            "today_wins": 0,
            "today_losses": 0,
            "today_pts": 0.0,
        },
        "oi_status": oi_status or {"loaded": 0, "total": 0, "ready": False, "expiry": "--"},
        "sig": "empty",
    }


def _bar_meta(candles: List[Dict]) -> Tuple[List[int], List[datetime], List[str], List[Tuple[int, int]]]:
    ts_list: List[int] = []
    dt_list: List[datetime] = []
    date_list: List[str] = []
    hm_list: List[Tuple[int, int]] = []
    for c in candles:
        t = int(c["time"])
        dt = datetime.fromtimestamp(t, tz=IST)
        ts_list.append(t)
        dt_list.append(dt)
        date_list.append(dt.date().isoformat())
        hm_list.append((dt.hour, dt.minute))
    return ts_list, dt_list, date_list, hm_list


def collect_candidate_strikes(candles: List[Dict]) -> List[int]:
    """Return unique 3-OTM NIFTY strikes needed for candidate signal candles, sorted closest to latest close."""
    n = len(candles)
    if n < 3:
        return []
    closes = [float(c["close"]) for c in candles]
    opens = [float(c["open"]) for c in candles]
    vols = [float(c.get("volume", 0) or 0) for c in candles]
    ema9 = compute_ema(closes, period=9)
    rsi14 = compute_rsi(closes, period=14)
    _, _, dates, hms = _bar_meta(candles)

    strikes = set()
    for i in range(2, n):
        e = ema9[i]
        r = rsi14[i]
        if e is None or r is None:
            continue
        hm = hms[i]
        if not ((9, 15) <= hm < (15, 15)):
            continue
        if dates[i - 1] != dates[i] or dates[i - 2] != dates[i]:
            continue
        v = vols[i]
        if not (v > 0 and v > vols[i - 1] and v > vols[i - 2]):
            continue
        o, cl = opens[i], closes[i]
        cross_up = cl > o and o < e and cl > e and r > 50.0
        cross_dn = cl < o and o > e and cl < e and r < 50.0
        if cross_up or cross_dn:
            atm = int(round(cl / 50.0) * 50)
            for off in (-150, -100, -50, 50, 100, 150):
                strikes.add(atm + off)

    ref_price = closes[-1]
    return sorted(strikes, key=lambda st: (abs(st - ref_price), st))


def collect_candidate_pairs(candles: List[Dict]) -> List[Tuple[int, str]]:
    """Return unique (strike, opt_type) pairs needed for 3-OTM OI checks, sorted closest to latest close."""
    n = len(candles)
    if n < 3:
        return []
    closes = [float(c["close"]) for c in candles]
    opens = [float(c["open"]) for c in candles]
    vols = [float(c.get("volume", 0) or 0) for c in candles]
    ema9 = compute_ema(closes, period=9)
    rsi14 = compute_rsi(closes, period=14)
    _, _, dates, hms = _bar_meta(candles)

    pairs = set()
    for i in range(2, n):
        e = ema9[i]
        r = rsi14[i]
        if e is None or r is None:
            continue
        hm = hms[i]
        if not ((9, 15) <= hm < (15, 15)):
            continue
        if dates[i - 1] != dates[i] or dates[i - 2] != dates[i]:
            continue
        v = vols[i]
        if not (v > 0 and v > vols[i - 1] and v > vols[i - 2]):
            continue
        o, cl = opens[i], closes[i]
        cross_up = cl > o and o < e and cl > e and r > 50.0
        cross_dn = cl < o and o > e and cl < e and r < 50.0
        if cross_up or cross_dn:
            atm = int(round(cl / 50.0) * 50)
            for off in (50, 100, 150):
                pairs.add((atm + off, "CE"))
                pairs.add((atm - off, "PE"))

    ref_price = closes[-1]
    return sorted(pairs, key=lambda p: (abs(p[0] - ref_price), p[0], p[1]))


def evaluate_nifty_ema9_oi_signals(
    candles: List[Dict],
    oi_by_time: Dict[int, Tuple[float, float]],
    timeframe: str = "1m",
    is_market_open: bool = False,
    oi_status: Optional[Dict] = None,
    view_dir: str = "auto",
    view_target: Optional[float] = None,
) -> Dict:
    """Evaluate confirmed historical + live forming signals and 1:2 RR trade outcomes."""
    v_dir = "up" if str(view_dir).lower() == "up" else ("down" if str(view_dir).lower() == "down" else "auto")
    v_tgt = round(float(view_target), 2) if (view_target and float(view_target) > 0) else None

    n = len(candles)
    if n < 3:
        return _empty_signals(timeframe, oi_status, view_dir=v_dir, view_target=v_tgt)

    opens = [float(c["open"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    closes = [float(c["close"]) for c in candles]
    vols = [float(c.get("volume", 0) or 0) for c in candles]
    ema9 = compute_ema(closes, period=9)
    rsi14 = compute_rsi(closes, period=14)
    ts_list, dt_list, dates, hms = _bar_meta(candles)

    latest_date = dates[-1]
    trades: List[Dict] = []
    forming_signal: Optional[Dict] = None
    active_trade: Optional[Dict] = None

    i = 2
    while i < n:
        e = ema9[i]
        r = rsi14[i]
        hm = hms[i]
        if e is None or r is None or not ((9, 15) <= hm < (15, 15)):
            i += 1
            continue
        if dates[i - 1] != dates[i] or dates[i - 2] != dates[i]:
            i += 1
            continue
        v = vols[i]
        if not (v > 0 and v > vols[i - 1] and v > vols[i - 2]):
            i += 1
            continue

        o, h, l, cl = opens[i], highs[i], lows[i], closes[i]
        long_cross = cl > o and o < e and cl > e and r > 50.0
        short_cross = cl < o and o > e and cl < e and r < 50.0

        # Apply user's Nifty Price View directional & target-zone filter
        if v_dir == "up":
            short_cross = False
            if v_tgt is not None and cl >= v_tgt:
                long_cross = False
        elif v_dir == "down":
            long_cross = False
            if v_tgt is not None and cl <= v_tgt:
                short_cross = False

        if not (long_cross or short_cross):
            i += 1
            continue

        t = ts_list[i]
        oi_pair = oi_by_time.get(t)
        if not oi_pair:
            i += 1
            continue
        ce_oi, pe_oi = float(oi_pair[0]), float(oi_pair[1])
        if ce_oi <= 0 and pe_oi <= 0:
            i += 1
            continue

        if long_cross:
            if not (pe_oi > ce_oi):
                i += 1
                continue
            side = "LONG"
            entry = round(cl, 2)
            sl = round(l - 5.0, 2)
            risk = round(entry - sl, 2)
            target = round(entry + 2.0 * risk, 2)
        else:
            if not (ce_oi > pe_oi):
                i += 1
                continue
            side = "SHORT"
            entry = round(cl, 2)
            sl = round(h + 5.0, 2)
            risk = round(sl - entry, 2)
            target = round(entry - 2.0 * risk, 2)

        if risk <= 0:
            i += 1
            continue

        # Live currently-forming last bar: show as preview, do NOT lock as confirmed trade yet
        if is_market_open and i == n - 1:
            forming_signal = {
                "side": side,
                "time": t,
                "time_str": dt_list[i].strftime("%H:%M"),
                "date": dates[i],
                "entry": entry,
                "sl": sl,
                "target": target,
                "risk": risk,
                "volume": int(v),
                "call_oi": round(ce_oi, 0),
                "put_oi": round(pe_oi, 0),
                "ema9": round(e, 2),
                "rsi14": round(float(r), 2),
            }
            break

        # Simulate exit forward within the same IST trading day (conservative SL-first tie-breaker)
        exit_idx = i
        exit_price = closes[i]
        outcome = "ACTIVE" if dates[i] == latest_date and hm < (15, 25) else "EOD"

        for j in range(i + 1, n):
            if dates[j] != dates[i]:
                # Previous day ended before reaching 15:25
                outcome = "EOD"
                break
            exit_idx = j
            if side == "LONG":
                if lows[j] <= sl:
                    exit_price = sl
                    outcome = "SL"
                    break
                if highs[j] >= target:
                    exit_price = target
                    outcome = "TARGET"
                    break
            else:
                if highs[j] >= sl:
                    exit_price = sl
                    outcome = "SL"
                    break
                if lows[j] <= target:
                    exit_price = target
                    outcome = "TARGET"
                    break
            if hms[j] >= (15, 25):
                exit_price = closes[j]
                outcome = "EOD"
                break
            exit_price = closes[j]

        if outcome == "ACTIVE" and dates[i] != latest_date:
            outcome = "EOD"

        pnl = round((exit_price - entry) if side == "LONG" else (entry - exit_price), 2)
        trade = {
            "side": side,
            "date": dates[i],
            "entry_time": t,
            "entry_time_str": dt_list[i].strftime("%H:%M"),
            "exit_time": ts_list[exit_idx],
            "exit_time_str": dt_list[exit_idx].strftime("%H:%M"),
            "entry": entry,
            "sl": sl,
            "target": target,
            "risk": risk,
            "exit": round(exit_price, 2),
            "outcome": outcome,
            "pnl": pnl,
            "volume": int(v),
            "call_oi": round(ce_oi, 0),
            "put_oi": round(pe_oi, 0),
            "ema9": round(e, 2),
            "rsi14": round(float(r), 2),
        }
        trades.append(trade)
        if outcome == "ACTIVE":
            active_trade = trade
            break
        i = exit_idx + 1

    closed = [t for t in trades if t["outcome"] != "ACTIVE"]
    wins = sum(1 for t in closed if t["pnl"] > 0)
    losses = sum(1 for t in closed if t["pnl"] < 0)
    targets = sum(1 for t in trades if t["outcome"] == "TARGET")
    sls = sum(1 for t in trades if t["outcome"] == "SL")
    eods = sum(1 for t in trades if t["outcome"] == "EOD")
    net_pts = round(sum(t["pnl"] for t in closed), 2)
    win_rate = round((wins / len(closed)) * 100.0, 1) if closed else 0.0

    today_trades = [t for t in trades if t["date"] == latest_date]
    today_closed = [t for t in today_trades if t["outcome"] != "ACTIVE"]
    today_wins = sum(1 for t in today_closed if t["pnl"] > 0)
    today_losses = sum(1 for t in today_closed if t["pnl"] < 0)
    today_pts = round(sum(t["pnl"] for t in today_closed), 2)

    signals_out = trades[-60:]
    latest_signal = signals_out[-1] if signals_out else None
    oi_st = oi_status or {"loaded": len(oi_by_time), "total": len(oi_by_time), "ready": True, "expiry": "--"}

    stats = {
        "total": len(trades),
        "wins": wins,
        "losses": losses,
        "targets": targets,
        "sls": sls,
        "eods": eods,
        "active": 1 if active_trade else 0,
        "win_rate": win_rate,
        "net_pts": net_pts,
        "today_date": latest_date,
        "today_trades": len(today_trades),
        "today_wins": today_wins,
        "today_losses": today_losses,
        "today_pts": today_pts,
    }

    target_reached = False
    if v_tgt is not None and closes:
        if v_dir == "up" and closes[-1] >= v_tgt:
            target_reached = True
        elif v_dir == "down" and closes[-1] <= v_tgt:
            target_reached = True
    view_obj = {"dir": v_dir, "target": v_tgt, "reached": target_reached}

    sig_payload = json.dumps(
        {
            "tf": timeframe,
            "cnt": len(signals_out),
            "last": latest_signal,
            "act": active_trade,
            "frm": forming_signal,
            "st": stats,
            "oi": oi_st,
            "vw": view_obj,
        },
        sort_keys=True,
    )
    sig = hashlib.sha1(sig_payload.encode("utf-8")).hexdigest()[:16]

    return {
        "timeframe": timeframe,
        "signals": signals_out,
        "active_trade": active_trade,
        "forming_signal": forming_signal,
        "latest_signal": latest_signal,
        "view": view_obj,
        "stats": stats,
        "oi_status": oi_st,
        "sig": sig,
    }
