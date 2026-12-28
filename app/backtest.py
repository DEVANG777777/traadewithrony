"""Isolated Strategy Backtest Engine for TradeWithRony (Nifty 1m/3m/5m & Stock ★ Multi-Day).

Read-only historical simulation: NEVER touches paper_trading DBs or broker order APIs.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.indicators import compute_ema, compute_rsi, evaluate_915_strategy

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_BACKTEST_STOCKS = [
    "RELIANCE",
    "HDFCBANK",
    "ICICIBANK",
    "SBIN",
    "INFY",
    "TCS",
    "AXISBANK",
    "LT",
    "BHARTIARTL",
    "KOTAKBANK",
]

_CACHE_LOCK = threading.Lock()
_RESULT_CACHE: Dict[Tuple, Tuple[float, Dict[str, Any]]] = {}


def _calc_charges(turnover_entry: float, turnover_exit: float, is_option: bool, include_charges: bool) -> float:
    if not include_charges:
        return 0.0
    brokerage = 40.0  # ₹20 entry + ₹20 exit
    tax_rate = 0.0012 if is_option else 0.0006
    return round(brokerage + (turnover_entry + turnover_exit) * tax_rate, 2)


def _summarize_trades(trades: List[Dict[str, Any]], starting_capital: float) -> Dict[str, Any]:
    total = len(trades)
    if total == 0:
        return {
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "breakevens": 0,
            "win_rate": 0.0,
            "gross_pnl": 0.0,
            "total_charges": 0.0,
            "net_pnl": 0.0,
            "net_pts": 0.0,
            "avg_pnl": 0.0,
            "profit_factor": 0.0,
            "max_drawdown": 0.0,
            "return_pct": 0.0,
        }
    wins = sum(1 for t in trades if t["net_pnl"] > 0.0)
    breakevens = sum(1 for t in trades if abs(t["net_pnl"]) <= 0.01 or t.get("exit_reason") == "Breakeven SL")
    losses = sum(1 for t in trades if t["net_pnl"] < 0.0)
    gross_total = round(sum(float(t["gross_pnl"]) for t in trades), 2)
    charges_total = round(sum(float(t["charges"]) for t in trades), 2)
    net_total = round(sum(float(t["net_pnl"]) for t in trades), 2)
    net_pts = round(sum(float(t.get("pts", 0.0)) for t in trades), 2)
    g_win = sum(float(t["net_pnl"]) for t in trades if float(t["net_pnl"]) > 0)
    g_loss = abs(sum(float(t["net_pnl"]) for t in trades if float(t["net_pnl"]) < 0))
    pf = round(g_win / g_loss, 2) if g_loss > 0 else (9.99 if g_win > 0 else 0.0)
    peak = starting_capital
    eq = starting_capital
    max_dd = 0.0
    for t in trades:
        eq += float(t["net_pnl"])
        if eq > peak:
            peak = eq
        dd = eq - peak
        if dd < max_dd:
            max_dd = dd
    return {
        "total_trades": total,
        "wins": wins,
        "losses": losses,
        "breakevens": breakevens,
        "win_rate": round((wins / total) * 100.0, 1),
        "gross_pnl": gross_total,
        "total_charges": charges_total,
        "net_pnl": net_total,
        "net_pts": net_pts,
        "avg_pnl": round(net_total / total, 2),
        "profit_factor": pf,
        "max_drawdown": round(max_dd, 2),
        "return_pct": round((net_total / starting_capital) * 100.0, 2) if starting_capital > 0 else 0.0,
    }


def _fetch_candles_patient(lc: Any, exchange: str, token: str, tf: str, fallback_ltp: float) -> List[Dict[str, Any]]:
    """Reuse RAM cache first; otherwise pause background scanner and wait out AB1021 backoff."""
    cache_key = f"{exchange}:{token}:{tf}"
    with lc._lock:
        hit = lc.candles_cache.get(cache_key)
        if hit and len(hit[1]) >= 20:
            return [dict(c) for c in hit[1]]
    for _attempt in range(3):
        with lc._lock:
            lc._chart_priority_until = max(lc._chart_priority_until, time.time() + 10.0)
            wait_rl = lc._rate_limit_until - time.time()
        if wait_rl > 0:
            time.sleep(min(wait_rl + 0.3, 8.0))
        bars = lc._get_candles(exchange, token, tf, fallback_ltp, blocking=True)
        if bars and len(bars) >= 20:
            return [dict(c) for c in bars]
        with lc._lock:
            hit = lc.candles_cache.get(cache_key)
            if hit and len(hit[1]) >= 20:
                return [dict(c) for c in hit[1]]
        time.sleep(1.2)
    return []


def simulate_nifty_candles(
    candles: List[Dict[str, Any]],
    timeframe: str,
    oi_by_time: Optional[Dict[int, Tuple[float, float]]] = None,
    *,
    use_oi_filter: bool = True,
    trailing_sl: bool = True,
    include_charges: bool = True,
    slippage_pct: float = 0.05,
    lot_size: int = 65,
    option_delta: float = 0.50,
    est_option_premium: float = 140.0,
) -> Dict[str, Any]:
    """Backtest Nifty 9-EMA + Vol(>prev 2) + RSI(14) + optional 3-OTM OI (1:2 RR)."""
    n = len(candles)
    if n < 20:
        return {"timeframe": timeframe, "bars": n, "days": 0, "oi_coverage_pct": 0.0, "summary": _summarize_trades([], 100000.0), "trades": []}

    closes = [float(c["close"]) for c in candles]
    opens = [float(c["open"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    vols = [float(c.get("volume", 0) or 0) for c in candles]
    ts_list = [int(c["time"]) for c in candles]
    dts = [datetime.fromtimestamp(t, tz=IST) for t in ts_list]
    dates = [dt.date().isoformat() for dt in dts]
    hms = [(dt.hour, dt.minute) for dt in dts]
    ema9 = compute_ema(closes, period=9)
    rsi14 = compute_rsi(closes, period=14)

    oi_map = oi_by_time or {}
    oi_hits = sum(1 for t in ts_list if t in oi_map and (oi_map[t][0] > 0 or oi_map[t][1] > 0))
    oi_cov = round((oi_hits / n) * 100.0, 1)

    trades: List[Dict[str, Any]] = []
    slip_pts_per_side = max(0.0, est_option_premium * (slippage_pct / 100.0))
    i = 2
    while i < n - 1:
        if dates[i] != dates[i - 1] or dates[i] != dates[i - 2]:
            i += 1
            continue
        if hms[i] < (9, 18) or hms[i] >= (15, 0):
            i += 1
            continue
        e = ema9[i]
        r = rsi14[i]
        if e is None or r is None:
            i += 1
            continue
        v = vols[i]
        if not (v > 0 and v > vols[i - 1] and v > vols[i - 2]):
            i += 1
            continue

        o, h, l, cl = opens[i], highs[i], lows[i], closes[i]
        long_cross = cl > o and o < e and cl > e and r > 50.0
        short_cross = cl < o and o > e and cl < e and r < 50.0
        if not (long_cross or short_cross):
            i += 1
            continue

        t = ts_list[i]
        if use_oi_filter:
            pair = oi_map.get(t)
            if not pair or (pair[0] <= 0 and pair[1] <= 0):
                i += 1
                continue
            ce_oi, pe_oi = float(pair[0]), float(pair[1])
            if long_cross and not (pe_oi > ce_oi):
                i += 1
                continue
            if short_cross and not (ce_oi > pe_oi):
                i += 1
                continue

        side = "LONG" if long_cross else "SHORT"
        entry = round(cl, 2)
        if side == "LONG":
            sl = round(l - 5.0, 2)
            risk = round(entry - sl, 2)
            target = round(entry + 2.0 * risk, 2)
        else:
            sl = round(h + 5.0, 2)
            risk = round(sl - entry, 2)
            target = round(entry - 2.0 * risk, 2)
        if risk <= 0:
            i += 1
            continue

        cur_sl = sl
        half_tgt = (entry + risk) if side == "LONG" else (entry - risk)
        exit_idx = i
        exit_price = closes[i]
        exit_reason = "15:15 Sq-Off"
        be_locked = False

        for j in range(i + 1, n):
            if dates[j] != dates[i]:
                exit_reason = "EOD"
                break
            exit_idx = j
            if side == "LONG":
                if lows[j] <= cur_sl:
                    exit_price = cur_sl
                    exit_reason = "Breakeven SL" if be_locked else "Stop-Loss"
                    break
                if highs[j] >= target:
                    exit_price = target
                    exit_reason = "Target"
                    break
                if trailing_sl and not be_locked and highs[j] >= half_tgt:
                    cur_sl = entry
                    be_locked = True
            else:
                if highs[j] >= cur_sl:
                    exit_price = cur_sl
                    exit_reason = "Breakeven SL" if be_locked else "Stop-Loss"
                    break
                if lows[j] <= target:
                    exit_price = target
                    exit_reason = "Target"
                    break
                if trailing_sl and not be_locked and lows[j] <= half_tgt:
                    cur_sl = entry
                    be_locked = True
            if hms[j] >= (15, 15):
                exit_price = closes[j]
                exit_reason = "15:15 Sq-Off"
                break
            exit_price = closes[j]

        pts = round((exit_price - entry) if side == "LONG" else (entry - exit_price), 2)
        opt_entry_val = est_option_premium * lot_size
        est_opt_move = pts * option_delta - (2.0 * slip_pts_per_side)
        gross_pnl = round(est_opt_move * lot_size, 2)
        charges = _calc_charges(opt_entry_val, max(0.0, opt_entry_val + gross_pnl), True, include_charges)
        net_pnl = round(gross_pnl - charges, 2)
        trades.append({
            "date": dates[i],
            "symbol": f"NIFTY ({timeframe})",
            "side": side,
            "entry_time": dts[i].strftime("%d %b %H:%M"),
            "exit_time": dts[exit_idx].strftime("%H:%M"),
            "entry": entry,
            "exit": round(exit_price, 2),
            "pts": pts,
            "gross_pnl": gross_pnl,
            "charges": charges,
            "net_pnl": net_pnl,
            "exit_reason": exit_reason,
        })
        i = exit_idx + 1

    return {
        "timeframe": timeframe,
        "bars": n,
        "days": len(set(dates)),
        "oi_coverage_pct": oi_cov,
        "summary": _summarize_trades(trades, 100000.0),
        "trades": list(reversed(trades))[:60],
    }


def simulate_stock_915_multiday(
    symbol_candles: Dict[str, List[Dict[str, Any]]],
    *,
    capital_per_trade: float = 50000.0,
    sl_pct: float = 0.75,
    target_pct: float = 1.50,
    trailing_sl: bool = True,
    include_charges: bool = True,
    slippage_pct: float = 0.05,
) -> Dict[str, Any]:
    """Walk every trading day across given 5m stock candles testing ★ (9:15 EMA+Vol) strategy."""
    trades: List[Dict[str, Any]] = []
    per_stock: List[Dict[str, Any]] = []
    all_days: set[str] = set()
    sl_f = max(0.1, float(sl_pct)) / 100.0
    tgt_f = max(0.2, float(target_pct)) / 100.0
    slip_f = max(0.0, float(slippage_pct)) / 100.0

    for sym, candles in symbol_candles.items():
        if not candles or len(candles) < 30:
            continue
        by_day_idx: Dict[str, List[int]] = {}
        dts = [datetime.fromtimestamp(int(c["time"]), tz=IST) for c in candles]
        for idx, dt in enumerate(dts):
            dk = dt.date().isoformat()
            all_days.add(dk)
            by_day_idx.setdefault(dk, []).append(idx)
        day_keys = sorted(by_day_idx.keys())
        sym_trades: List[Dict[str, Any]] = []

        for d_pos in range(1, len(day_keys)):
            dk = day_keys[d_pos]
            day_idxs = by_day_idx[dk]
            if len(day_idxs) < 2:
                continue
            first_i = day_idxs[0]
            # Evaluate 9:15 bar against prior trading day using the real strategy function
            sub_candles = candles[: first_i + 1]
            g_res = evaluate_915_strategy(sub_candles, side="gainer")
            l_res = evaluate_915_strategy(sub_candles, side="loser")
            matched_side = "gainer" if g_res.get("matched") else ("loser" if l_res.get("matched") else "")
            if not matched_side:
                continue

            raw_entry = float(candles[first_i]["close"])
            if raw_entry <= 0:
                continue
            direction = "BUY" if matched_side == "gainer" else "SELL"
            entry = round(raw_entry * (1.0 + slip_f if direction == "BUY" else 1.0 - slip_f), 2)
            qty = int(capital_per_trade // entry)
            if qty <= 0:
                continue

            if direction == "BUY":
                sl = round(entry * (1.0 - sl_f), 2)
                tgt = round(entry * (1.0 + tgt_f), 2)
                half_tgt = round(entry + (tgt - entry) * 0.5, 2)
            else:
                sl = round(entry * (1.0 + sl_f), 2)
                tgt = round(entry * (1.0 - tgt_f), 2)
                half_tgt = round(entry - (entry - tgt) * 0.5, 2)

            cur_sl = sl
            be_locked = False
            exit_idx = first_i
            raw_exit = raw_entry
            exit_reason = "15:15 Sq-Off"

            for j in day_idxs[1:]:
                bar = candles[j]
                hm = (dts[j].hour, dts[j].minute)
                exit_idx = j
                if direction == "BUY":
                    if float(bar["low"]) <= cur_sl:
                        raw_exit = cur_sl
                        exit_reason = "Breakeven SL" if be_locked else "Stop-Loss"
                        break
                    if float(bar["high"]) >= tgt:
                        raw_exit = tgt
                        exit_reason = "Target"
                        break
                    if trailing_sl and not be_locked and float(bar["high"]) >= half_tgt:
                        cur_sl = entry
                        be_locked = True
                else:
                    if float(bar["high"]) >= cur_sl:
                        raw_exit = cur_sl
                        exit_reason = "Breakeven SL" if be_locked else "Stop-Loss"
                        break
                    if float(bar["low"]) <= tgt:
                        raw_exit = tgt
                        exit_reason = "Target"
                        break
                    if trailing_sl and not be_locked and float(bar["low"]) <= half_tgt:
                        cur_sl = entry
                        be_locked = True
                if hm >= (15, 15):
                    raw_exit = float(bar["close"])
                    exit_reason = "15:15 Sq-Off"
                    break
                raw_exit = float(bar["close"])

            exit_p = round(raw_exit * (1.0 - slip_f if direction == "BUY" else 1.0 + slip_f), 2)
            gross_pnl = round(((exit_p - entry) if direction == "BUY" else (entry - exit_p)) * qty, 2)
            charges = _calc_charges(entry * qty, exit_p * qty, False, include_charges)
            net_pnl = round(gross_pnl - charges, 2)
            tr = {
                "date": dk,
                "symbol": sym,
                "side": direction,
                "entry_time": dts[first_i].strftime("%d %b %H:%M"),
                "exit_time": dts[exit_idx].strftime("%H:%M"),
                "qty": qty,
                "entry": entry,
                "exit": exit_p,
                "pts": round((exit_p - entry) if direction == "BUY" else (entry - exit_p), 2),
                "gross_pnl": gross_pnl,
                "charges": charges,
                "net_pnl": net_pnl,
                "exit_reason": exit_reason,
            }
            sym_trades.append(tr)
            trades.append(tr)

        if sym_trades:
            s_sum = _summarize_trades(sym_trades, 100000.0)
            per_stock.append({"symbol": sym, **s_sum})

    trades.sort(key=lambda x: (x["date"], x["entry_time"]), reverse=True)
    per_stock.sort(key=lambda x: x["net_pnl"], reverse=True)
    return {
        "stocks_tested": len(symbol_candles),
        "days_covered": len(all_days),
        "summary": _summarize_trades(trades, 100000.0),
        "per_stock": per_stock,
        "trades": trades[:100],
    }


def run_backtest(
    engine: Any,
    *,
    mode: str = "nifty",
    capital: float = 50000.0,
    sl_pct: float = 0.75,
    target_pct: float = 1.50,
    slippage_pct: float = 0.05,
    include_charges: bool = True,
    trailing_sl: bool = True,
    use_oi_filter: bool = True,
    symbols: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Run read-only Nifty (1m vs 3m vs 5m) or Stock ★ multi-day backtest on active engine."""
    bt_mode = "stocks" if str(mode).lower() == "stocks" else "nifty"
    src_mode = str(getattr(engine, "active_mode", "simulation"))
    cache_key = (
        bt_mode,
        src_mode,
        round(float(capital), 0),
        round(float(sl_pct), 2),
        round(float(target_pct), 2),
        round(float(slippage_pct), 2),
        bool(include_charges),
        bool(trailing_sl),
        bool(use_oi_filter),
        tuple(symbols or DEFAULT_BACKTEST_STOCKS),
    )
    now_t = time.time()
    with _CACHE_LOCK:
        hit = _RESULT_CACHE.get(cache_key)
        if hit and (now_t - hit[0]) < 60.0:
            return hit[1]

    if bt_mode == "nifty":
        tfs = ("1m", "3m", "5m")
        results: List[Dict[str, Any]] = []
        lot_size = 65
        note = ""
        if src_mode == "live":
            lc = engine.live_client
            n_tok = "99926000"
            with lc._lock:
                nifty_ltp = float(lc.quotes.get(n_tok, {}).get("ltp") or 0.0)
                fut_tok = str(lc.nifty_fut_token or "")
                lot_size = int(lc.lotsize_by_name.get("NIFTY", 65) or 65)
                live_oc = lc._build_4col_option_chain("NIFTY", nifty_ltp) if nifty_ltp > 0 else {}
            for tf in tfs:
                candles = _fetch_candles_patient(lc, "NSE", n_tok, tf, nifty_ltp)
                if fut_tok and candles:
                    fut_c = _fetch_candles_patient(lc, "NFO", fut_tok, tf, nifty_ltp)
                    f_vol = {c["time"]: int(c.get("volume") or 0) for c in fut_c}
                    for c in candles:
                        if not c.get("volume"):
                            c["volume"] = f_vol.get(c["time"], 0)
                oi_by_time, _oi_st = lc._build_nifty_oi_by_time(candles, tf, live_oc) if candles else ({}, {})
                results.append(
                    simulate_nifty_candles(
                        candles,
                        tf,
                        oi_by_time=oi_by_time,
                        use_oi_filter=use_oi_filter,
                        trailing_sl=trailing_sl,
                        include_charges=include_charges,
                        slippage_pct=slippage_pct,
                        lot_size=lot_size,
                    )
                )
            note = "Real Angel One candles + Futures volume. Option ₹ P&L estimated via delta=0.50 & current ATM premium (~₹140). Older bars without cached OI are excluded when OI filter is ON."
        else:
            sim = engine.simulator
            for tf in tfs:
                candles = [dict(c) for c in sim._get_or_init_candles("NIFTY 50", "index", tf)]
                results.append(
                    simulate_nifty_candles(
                        candles,
                        tf,
                        oi_by_time=None,
                        use_oi_filter=False,
                        trailing_sl=trailing_sl,
                        include_charges=include_charges,
                        slippage_pct=slippage_pct,
                        lot_size=65,
                    )
                )
            note = "Simulation demo data (connect Angel One Live for real NSE backtest)."

        best_tf = ""
        best_net = None
        for r in results:
            net = float(r["summary"]["net_pnl"])
            if r["summary"]["total_trades"] > 0 and (best_net is None or net > best_net):
                best_net = net
                best_tf = r["timeframe"]

        payload = {
            "ok": True,
            "mode": "nifty",
            "data_source": src_mode,
            "lot_size": lot_size,
            "trailing_sl": trailing_sl,
            "include_charges": include_charges,
            "use_oi_filter": use_oi_filter,
            "best_timeframe": best_tf,
            "note": note,
            "timeframes": results,
        }
    else:
        sym_list = list(symbols or DEFAULT_BACKTEST_STOCKS)[:12]
        sym_candles: Dict[str, List[Dict[str, Any]]] = {}
        if src_mode == "live":
            lc = engine.live_client
            for sym in sym_list:
                with lc._lock:
                    tok = str(lc.eq_tokens.get(sym, "") or "")
                    ltp = float(lc.quotes.get(tok, {}).get("ltp") or 0.0) if tok else 0.0
                if not tok:
                    continue
                c_list = _fetch_candles_patient(lc, "NSE", tok, "5m", ltp)
                if c_list:
                    sym_candles[sym] = c_list
            note = "Real Angel One 5m OHLCV candles across last ~7 trading days (★ 9:15 EMA+Vol rule only; historical stock OI unavailable)."
        else:
            sim = engine.simulator
            for sym in sym_list:
                sym_candles[sym] = [dict(c) for c in sim._get_or_init_candles(sym, "spot", "5m")]
            note = "Simulation demo data (connect Angel One Live for real NSE backtest)."

        res = simulate_stock_915_multiday(
            sym_candles,
            capital_per_trade=capital,
            sl_pct=sl_pct,
            target_pct=target_pct,
            trailing_sl=trailing_sl,
            include_charges=include_charges,
            slippage_pct=slippage_pct,
        )
        payload = {
            "ok": True,
            "mode": "stocks",
            "data_source": src_mode,
            "capital_per_trade": capital,
            "sl_pct": sl_pct,
            "target_pct": target_pct,
            "trailing_sl": trailing_sl,
            "include_charges": include_charges,
            "note": note,
            **res,
        }

    has_data = (
        any(r["bars"] >= 20 for r in payload.get("timeframes", []))
        if bt_mode == "nifty"
        else int(payload.get("days_covered", 0)) >= 2
    )
    if has_data:
        with _CACHE_LOCK:
            _RESULT_CACHE[cache_key] = (now_t, payload)
    return payload
