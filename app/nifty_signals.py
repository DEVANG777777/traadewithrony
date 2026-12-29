"""Nifty 50 1m 9-EMA Cross + Volume (> prev 2 candles) + 3-OTM OI Signal Engine (1:1.5 RR, Today's Chart).

Exact Strategy Rules:
- LONG:
    * Green candle (close > open) crosses 9 EMA from below to above (open < ema9 and close > ema9)
    * Candle volume > BOTH previous 2 candles' volumes (same trading day, volume > 0)
    * 3 OTM Strike Price OI Sum: Put OI > Call OI (opposite to Call writers)
    * Entry = close
    * SL = min(prev_1_low, prev_2_low) - 3 pts
    * Target = Entry + 1.5 * (Entry - SL)
- SHORT:
    * Red candle (close < open) crosses 9 EMA from above to below (open > ema9 and close < ema9)
    * Candle volume > BOTH previous 2 candles' volumes (same trading day, volume > 0)
    * 3 OTM Strike Price OI Sum: Call OI > Put OI (opposite to Put writers)
    * Entry = close
    * SL = max(prev_1_high, prev_2_high) + 3 pts
    * Target = Entry - 1.5 * (SL - Entry)
- Positions start drawing strictly from today's chart (`latest_date`), while 9 EMA warms up on all loaded candles.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from app.indicators import compute_ema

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
        "active_trades": [],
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
    """Return unique 3-OTM NIFTY strikes for today's candidate signal candles, sorted closest to latest close."""
    n = len(candles)
    if n < 3:
        return []
    closes = [float(c["close"]) for c in candles]
    opens = [float(c["open"]) for c in candles]
    vols = [float(c.get("volume", 0) or 0) for c in candles]
    ema9 = compute_ema(closes, period=9)
    _, _, dates, hms = _bar_meta(candles)
    latest_date = dates[-1]

    strikes = set()
    for i in range(2, n):
        if dates[i] != latest_date:
            continue
        e = ema9[i]
        if e is None:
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
        cross_up = cl > o and o < e and cl > e
        cross_dn = cl < o and o > e and cl < e
        if cross_up or cross_dn:
            atm = int(round(cl / 50.0) * 50)
            for off in (-150, -100, -50, 50, 100, 150):
                strikes.add(atm + off)

    ref_price = closes[-1]
    return sorted(strikes, key=lambda st: (abs(st - ref_price), st))


def collect_candidate_pairs(candles: List[Dict]) -> List[Tuple[int, str]]:
    """Return unique (strike, opt_type) pairs for today's candidate candles, sorted closest to latest close."""
    n = len(candles)
    if n < 3:
        return []
    closes = [float(c["close"]) for c in candles]
    opens = [float(c["open"]) for c in candles]
    vols = [float(c.get("volume", 0) or 0) for c in candles]
    ema9 = compute_ema(closes, period=9)
    _, _, dates, hms = _bar_meta(candles)
    latest_date = dates[-1]

    pairs = set()
    for i in range(2, n):
        if dates[i] != latest_date:
            continue
        e = ema9[i]
        if e is None:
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
        cross_up = cl > o and o < e and cl > e
        cross_dn = cl < o and o > e and cl < e
        if cross_up or cross_dn:
            atm = int(round(cl / 50.0) * 50)
            for off in (50, 100, 150):
                pairs.add((atm + off, "CE"))
                pairs.add((atm - off, "PE"))

    ref_price = closes[-1]
    return sorted(pairs, key=lambda p: (abs(p[0] - ref_price), p[0], p[1]))


def evaluate_nifty_ema9_oi_signals(
    candles: List[Dict],
    oi_by_time: Optional[Dict[int, Tuple[float, float]]] = None,
    timeframe: str = "1m",
    is_market_open: bool = False,
    oi_status: Optional[Dict] = None,
    view_dir: str = "auto",
    view_target: Optional[float] = None,
) -> Dict:
    """Evaluate today's 9-EMA cross + Volume (> prev 2) + 3-OTM OI signals with Prev-2 ±3 SL and 1:1.5 RR."""
    v_dir = "up" if str(view_dir).lower() == "up" else ("down" if str(view_dir).lower() == "down" else "auto")
    v_tgt = round(float(view_target), 2) if (view_target and float(view_target) > 0) else None
    oi_map = oi_by_time or {}

    n = len(candles)
    if n < 3:
        return _empty_signals(timeframe, oi_status, view_dir=v_dir, view_target=v_tgt)

    opens = [float(c["open"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    closes = [float(c["close"]) for c in candles]
    vols = [float(c.get("volume", 0) or 0) for c in candles]
    # Compute 9 EMA across ALL loaded candles so 09:15 today is warmed up
    ema9 = compute_ema(closes, period=9)
    ts_list, dt_list, dates, hms = _bar_meta(candles)

    latest_date = dates[-1]
    trades: List[Dict] = []
    active_trades: List[Dict] = []
    forming_signal: Optional[Dict] = None
    active_trade: Optional[Dict] = None

    i = 2
    while i < n:
        # Draw positions strictly starting from today's chart (latest_date)
        if dates[i] != latest_date:
            i += 1
            continue
        e = ema9[i]
        hm = hms[i]
        if e is None or not ((9, 15) <= hm < (15, 15)):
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
        long_cross = cl > o and o < e and cl > e
        short_cross = cl < o and o > e and cl < e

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
        oi_pair = oi_map.get(t)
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
            sl_idx = (i - 1) if lows[i - 1] <= lows[i - 2] else (i - 2)
            entry = round(cl, 2)
            sl = round(min(lows[i - 1], lows[i - 2]) - 3.0, 2)
            risk = round(entry - sl, 2)
            target = round(entry + 1.5 * risk, 2)
            opt_type = "CE"
            atm = int(round(cl / 50.0) * 50)
            itm_strike = atm - 50
        else:
            if not (ce_oi > pe_oi):
                i += 1
                continue
            side = "SHORT"
            sl_idx = (i - 1) if highs[i - 1] >= highs[i - 2] else (i - 2)
            entry = round(cl, 2)
            sl = round(max(highs[i - 1], highs[i - 2]) + 3.0, 2)
            risk = round(sl - entry, 2)
            target = round(entry - 1.5 * risk, 2)
            opt_type = "PE"
            atm = int(round(cl / 50.0) * 50)
            itm_strike = atm + 50

        sl_time = ts_list[sl_idx]
        sl_time_str = dt_list[sl_idx].strftime("%H:%M")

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
                "sl_time": sl_time,
                "sl_time_str": sl_time_str,
                "target": target,
                "risk": risk,
                "rr": 1.5,
                "opt_type": opt_type,
                "itm_strike": itm_strike,
                "volume": int(v),
                "call_oi": round(ce_oi, 0),
                "put_oi": round(pe_oi, 0),
                "ema9": round(e, 2),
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
            "sl_time": sl_time,
            "sl_time_str": sl_time_str,
            "target": target,
            "risk": risk,
            "rr": 1.5,
            "opt_type": opt_type,
            "itm_strike": itm_strike,
            "exit": round(exit_price, 2),
            "outcome": outcome,
            "pnl": pnl,
            "volume": int(v),
            "call_oi": round(ce_oi, 0),
            "put_oi": round(pe_oi, 0),
            "ema9": round(e, 2),
        }
        trades.append(trade)
        if outcome == "ACTIVE":
            active_trades.append(trade)
            active_trade = trade
        # Allow overlapping / concurrent signals when a previous trade is still active
        i += 1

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
    oi_st = oi_status or {"loaded": len(oi_map), "total": len(oi_map), "ready": True, "expiry": "--"}

    stats = {
        "total": len(trades),
        "wins": wins,
        "losses": losses,
        "targets": targets,
        "sls": sls,
        "eods": eods,
        "active": len(active_trades),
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
        "active_trades": active_trades,
        "forming_signal": forming_signal,
        "latest_signal": latest_signal,
        "view": view_obj,
        "stats": stats,
        "oi_status": oi_st,
        "sig": sig,
    }


def resolve_option_trade_from_candles(
    sig: Dict,
    opt_candles: List[Dict],
    contract_name: str,
    strike: float,
    opt_type: str,
    lot_size: int = 65,
    auto_sq_hhmm: Tuple[int, int] = (15, 15),
    is_market_open: bool = False,
) -> Optional[Dict]:
    """Map a Nifty 1m signal onto the matching ITM option 1m candles (same entry minute, SL minute low, 1:1.5 RR)."""
    if not sig or not opt_candles:
        return None
    entry_ts = int(sig.get("entry_time") or sig.get("time") or 0)
    if entry_ts <= 0:
        return None
    sl_ts = int(sig.get("sl_time") or (entry_ts - 60))
    trade_date = str(sig.get("date") or datetime.fromtimestamp(entry_ts, tz=IST).date().isoformat())

    idx_by_ts: Dict[int, int] = {}
    for idx_c, c in enumerate(opt_candles):
        idx_by_ts[int(c["time"])] = idx_c

    def _find_idx(target_ts: int) -> Optional[int]:
        if target_ts in idx_by_ts:
            return idx_by_ts[target_ts]
        for off in (-60, 60):
            if (target_ts + off) in idx_by_ts:
                return idx_by_ts[target_ts + off]
        return None

    e_idx = _find_idx(entry_ts)
    if e_idx is None:
        return None
    ec = opt_candles[e_idx]
    entry_price = round(max(0.05, float(ec["close"])), 2)
    actual_entry_ts = int(ec["time"])
    entry_dt = datetime.fromtimestamp(actual_entry_ts, tz=IST)

    sl_idx = _find_idx(sl_ts)
    sl_price: Optional[float] = None
    actual_sl_ts = sl_ts
    if sl_idx is not None:
        cand_low = round(float(opt_candles[sl_idx]["low"]), 2)
        actual_sl_ts = int(opt_candles[sl_idx]["time"])
        if 0.05 <= cand_low < entry_price:
            sl_price = cand_low

    if sl_price is None:
        lows_fb: List[float] = []
        for ts_fb in (sl_ts, entry_ts - 60, entry_ts - 120, entry_ts):
            ix = _find_idx(ts_fb)
            if ix is not None:
                lv = float(opt_candles[ix]["low"])
                if 0.05 <= lv < entry_price:
                    lows_fb.append(lv)
        if lows_fb:
            sl_price = round(min(lows_fb), 2)
        else:
            sl_price = round(max(0.05, entry_price * 0.85), 2)

    risk_pts = round(entry_price - sl_price, 2)
    if risk_pts <= 0:
        sl_price = round(max(0.05, entry_price - 0.5), 2)
        risk_pts = round(entry_price - sl_price, 2)
    target_price = round(entry_price + 1.5 * risk_pts, 2)
    qty = max(1, int(lot_size or 65))
    risk_rs = round(risk_pts * qty, 2)
    reward_rs = round((target_price - entry_price) * qty, 2)

    # Simulate forward exit on ITM option 1m candles (SL-first conservative tie-breaker)
    exit_price = entry_price
    exit_ts = actual_entry_ts
    exit_reason = ""
    is_open = False
    sq_lbl = f"{auto_sq_hhmm[0]:02d}:{auto_sq_hhmm[1]:02d} Auto Sq-Off"

    for j in range(e_idx + 1, len(opt_candles)):
        bar = opt_candles[j]
        bt = int(bar["time"])
        bdt = datetime.fromtimestamp(bt, tz=IST)
        if bdt.date().isoformat() != trade_date:
            exit_reason = "EOD Auto Sq-Off"
            break
        b_low = float(bar["low"])
        b_high = float(bar["high"])
        b_close = float(bar["close"])
        exit_ts = bt
        if b_low <= sl_price:
            exit_price = sl_price
            exit_reason = "Stop-Loss"
            break
        if b_high >= target_price:
            exit_price = target_price
            exit_reason = "Target"
            break
        if (bdt.hour, bdt.minute) >= auto_sq_hhmm:
            exit_price = round(b_close, 2)
            exit_reason = sq_lbl
            break
        exit_price = round(b_close, 2)

    if not exit_reason:
        if is_market_open and entry_dt.date().isoformat() == datetime.now(IST).date().isoformat():
            is_open = True
        else:
            exit_reason = "EOD Auto Sq-Off"

    exit_dt = datetime.fromtimestamp(exit_ts, tz=IST)
    sl_dt_str = datetime.fromtimestamp(actual_sl_ts, tz=IST).strftime("%H:%M")
    sig_side = str(sig.get("side") or ("LONG" if opt_type == "CE" else "SHORT")).upper()

    return {
        "symbol": "NIFTY",
        "contract_name": contract_name,
        "strike": float(strike),
        "option_type": opt_type,
        "lot_size": qty,
        "lots": 1,
        "qty": qty,
        "signal_side": sig_side,
        "trade_date": trade_date,
        "signal_key": f"NIFTY_{entry_ts}_{sig_side}",
        "entry_ts": actual_entry_ts,
        "entry_time_str": entry_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "entry_hm": entry_dt.strftime("%H:%M"),
        "sl_ts": actual_sl_ts,
        "sl_hm": sl_dt_str,
        "exit_ts": exit_ts,
        "exit_time_str": exit_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "exit_hm": exit_dt.strftime("%H:%M"),
        "signal_price": entry_price,
        "entry_price": entry_price,
        "sl_price": sl_price,
        "target_price": target_price,
        "exit_price": round(exit_price, 2),
        "current_ltp": round(exit_price, 2),
        "risk_pts": risk_pts,
        "risk_rs": risk_rs,
        "reward_rs": reward_rs,
        "exit_reason": exit_reason,
        "is_open": is_open,
        "signal_reason": f"Nifty {sig_side} {sig.get('entry_time_str', entry_dt.strftime('%H:%M'))} → {contract_name} (SL {sl_dt_str} Low)",
    }


def _tf_to_seconds(tf: str) -> int:
    m = {"1m": 60, "3m": 180, "5m": 300, "10m": 600, "15m": 900, "30m": 1800, "1H": 3600, "1D": 86400}
    return m.get(str(tf or "1m"), 60)


def _align_sig_to_opt_bar(sig: Dict, opt_candles: List[Dict], step_sec: int) -> Dict:
    """Align a 1m signal's entry_time/sl_time to the nearest bar in opt_candles when timeframe > 1m."""
    if step_sec <= 60 or not opt_candles:
        return sig
    bar_ts = [int(c["time"]) for c in opt_candles]
    out = dict(sig)
    for k in ("entry_time", "sl_time", "time"):
        val = int(sig.get(k) or 0)
        if val <= 0:
            continue
        # Prefer the bar containing val (bar_t <= val < bar_t + step_sec), else nearest
        best = None
        for bt in bar_ts:
            if bt <= val < bt + step_sec:
                best = bt
                break
        if best is None:
            best = min(bar_ts, key=lambda bt: abs(bt - val))
            if abs(best - val) > step_sec:
                continue
        out[k] = best
    return out


def build_option_chart_signals(
    nifty_sigs: Optional[Dict],
    opt_candles: List[Dict],
    contract_name: str,
    strike: float,
    opt_type: str,
    lot_size: int = 65,
    timeframe: str = "1m",
    is_market_open: bool = False,
) -> Dict:
    """Map Nifty 1m signals onto an ITM Option chart overlay payload (Entry close, SL low, 1:1.5 RR, 1-lot ₹)."""
    ot = "PE" if str(opt_type).upper() == "PE" else "CE"
    want_side = "SHORT" if ot == "PE" else "LONG"
    qty = max(1, int(lot_size or 65))
    step_sec = _tf_to_seconds(timeframe)

    base = _empty_signals(timeframe)
    base["is_option"] = True
    base["option_type"] = ot
    base["contract_name"] = contract_name
    base["strike"] = float(strike or 0.0)
    base["lot_size"] = qty
    base["active_trades"] = []
    if not nifty_sigs or not opt_candles:
        return base

    trades: List[Dict] = []
    active_trades: List[Dict] = []
    active_trade: Optional[Dict] = None

    for raw_sig in (nifty_sigs.get("signals") or []):
        if str(raw_sig.get("side", "")).upper() != want_side:
            continue
        aligned = _align_sig_to_opt_bar(raw_sig, opt_candles, step_sec)
        tr = resolve_option_trade_from_candles(
            aligned, opt_candles, contract_name, float(strike or 0.0), ot,
            lot_size=qty, auto_sq_hhmm=(15, 15), is_market_open=is_market_open,
        )
        if not tr:
            continue
        outcome = "ACTIVE" if tr.get("is_open") else (
            "TARGET" if tr["exit_reason"] == "Target" else (
                "SL" if tr["exit_reason"] == "Stop-Loss" else "EOD"
            )
        )
        pnl = round(float(tr["exit_price"]) - float(tr["entry_price"]), 2)
        item = {
            "side": "LONG",  # Buying CE or PE: Target box green above Entry, SL box red below Entry
            "nifty_side": want_side,
            "option_type": ot,
            "contract_name": contract_name,
            "date": tr["trade_date"],
            "entry_time": tr["entry_ts"],
            "entry_time_str": tr["entry_hm"],
            "exit_time": tr["exit_ts"],
            "exit_time_str": tr["exit_hm"],
            "sl_time_str": tr["sl_hm"],
            "entry": tr["entry_price"],
            "sl": tr["sl_price"],
            "target": tr["target_price"],
            "risk": tr["risk_pts"],
            "risk_rs": tr["risk_rs"],
            "reward_rs": tr["reward_rs"],
            "rr": 1.5,
            "exit": tr["exit_price"],
            "outcome": outcome,
            "pnl": pnl,
            "pnl_rs": round(pnl * qty, 2),
            "volume": int(raw_sig.get("volume") or 0),
            "call_oi": float(raw_sig.get("call_oi") or 0.0),
            "put_oi": float(raw_sig.get("put_oi") or 0.0),
            "ema9": float(raw_sig.get("ema9") or 0.0),
        }
        trades.append(item)
        if outcome == "ACTIVE":
            active_trades.append(item)
            active_trade = item

    forming_signal: Optional[Dict] = None
    raw_frm = nifty_sigs.get("forming_signal")
    if isinstance(raw_frm, dict) and str(raw_frm.get("side", "")).upper() == want_side:
        aligned_frm = _align_sig_to_opt_bar(raw_frm, opt_candles, step_sec)
        tr_f = resolve_option_trade_from_candles(
            aligned_frm, opt_candles, contract_name, float(strike or 0.0), ot,
            lot_size=qty, auto_sq_hhmm=(15, 15), is_market_open=True,
        )
        if tr_f:
            forming_signal = {
                "side": "LONG",
                "nifty_side": want_side,
                "option_type": ot,
                "time": tr_f["entry_ts"],
                "time_str": tr_f["entry_hm"],
                "date": tr_f["trade_date"],
                "entry": tr_f["entry_price"],
                "sl": tr_f["sl_price"],
                "sl_time_str": tr_f["sl_hm"],
                "target": tr_f["target_price"],
                "risk": tr_f["risk_pts"],
                "risk_rs": tr_f["risk_rs"],
                "reward_rs": tr_f["reward_rs"],
                "rr": 1.5,
            }

    closed = [t for t in trades if t["outcome"] != "ACTIVE"]
    wins = sum(1 for t in closed if t["pnl"] > 0)
    losses = sum(1 for t in closed if t["pnl"] < 0)
    targets = sum(1 for t in trades if t["outcome"] == "TARGET")
    sls = sum(1 for t in trades if t["outcome"] == "SL")
    eods = sum(1 for t in trades if t["outcome"] == "EOD")
    net_pts = round(sum(t["pnl"] for t in closed), 2)
    net_rs = round(net_pts * qty, 2)
    win_rate = round((wins / len(closed)) * 100.0, 1) if closed else 0.0
    latest_date = (nifty_sigs.get("stats") or {}).get("today_date") or (trades[-1]["date"] if trades else "")
    today_trades = [t for t in trades if t["date"] == latest_date]
    today_closed = [t for t in today_trades if t["outcome"] != "ACTIVE"]
    today_wins = sum(1 for t in today_closed if t["pnl"] > 0)
    today_losses = sum(1 for t in today_closed if t["pnl"] < 0)
    today_pts = round(sum(t["pnl"] for t in today_closed), 2)

    signals_out = trades[-60:]
    latest_signal = signals_out[-1] if signals_out else None
    stats = {
        "total": len(trades),
        "wins": wins,
        "losses": losses,
        "targets": targets,
        "sls": sls,
        "eods": eods,
        "active": len(active_trades),
        "win_rate": win_rate,
        "net_pts": net_pts,
        "net_rs": net_rs,
        "today_date": latest_date,
        "today_trades": len(today_trades),
        "today_wins": today_wins,
        "today_losses": today_losses,
        "today_pts": today_pts,
    }
    sig_payload = json.dumps(
        {
            "opt": contract_name,
            "tf": timeframe,
            "cnt": len(signals_out),
            "last": latest_signal,
            "act": active_trade,
            "frm": forming_signal,
            "st": stats,
        },
        sort_keys=True,
    )
    sig_hash = hashlib.sha1(sig_payload.encode("utf-8")).hexdigest()[:16]

    return {
        "timeframe": timeframe,
        "is_option": True,
        "option_type": ot,
        "contract_name": contract_name,
        "strike": float(strike or 0.0),
        "lot_size": qty,
        "signals": signals_out,
        "active_trade": active_trade,
        "active_trades": active_trades,
        "forming_signal": forming_signal,
        "latest_signal": latest_signal,
        "view": {"dir": "auto", "target": None, "reached": False},
        "stats": stats,
        "oi_status": {"loaded": 0, "total": 0, "ready": True, "expiry": "--"},
        "sig": sig_hash,
    }
