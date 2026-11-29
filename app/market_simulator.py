"""Realistic 1-second live market simulator supporting multi-timeframe charts and all 7 NSE indices."""

from __future__ import annotations

import hashlib
import math
import random
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Tuple

from app.config import INDEX_CONSTITUENTS, INDEX_META, INDEX_ORDER, STOCK_CATALOG, resolve_index_name
from app.indicators import (
    TIMEFRAME_CONFIG,
    enrich_candles_with_indicators,
    evaluate_915_strategy,
    infer_strike_step,
    normalize_candle_type,
    normalize_timeframe,
    round_to_strike,
)

IST = timezone(timedelta(hours=5, minutes=30))


def _seeded_rng(key: str) -> random.Random:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return random.Random(int(digest[:12], 16))


def _nse_bar_times(timeframe: str, bars: int = 80) -> List[int]:
    """Generate bar timestamps strictly within NSE trading hours (09:15..15:25 IST) or Daily weekdays."""
    tf = normalize_timeframe(timeframe)
    step_sec = TIMEFRAME_CONFIG[tf]["seconds"]
    now_ist = datetime.now(IST)

    if tf == "1D":
        d = now_ist.date()
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        out: List[int] = []
        while len(out) < bars:
            if d.weekday() < 5:
                out.append(int(datetime(d.year, d.month, d.day, 15, 25, tzinfo=IST).timestamp()))
            d -= timedelta(days=1)
        out.reverse()
        return out

    mkt_open = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
    mkt_close = now_ist.replace(hour=15, minute=25, second=0, microsecond=0)
    cur_end = mkt_close if now_ist > mkt_close else (
        (mkt_close - timedelta(days=1)) if now_ist < mkt_open else now_ist
    )
    end_ts = (int(cur_end.timestamp()) // step_sec) * step_sec
    cur_dt = datetime.fromtimestamp(end_ts, tz=IST)

    times: List[int] = []
    while len(times) < bars:
        hm = (cur_dt.hour, cur_dt.minute)
        if cur_dt.weekday() < 5 and (9, 15) <= hm <= (15, 25):
            times.append(int(cur_dt.timestamp()))
            cur_dt -= timedelta(seconds=step_sec)
        else:
            prev_day = cur_dt.date() - timedelta(days=1) if hm < (9, 15) else cur_dt.date()
            while prev_day.weekday() >= 5:
                prev_day -= timedelta(days=1)
            # Align last session candle cleanly to <= 15:25 on step_sec grid
            close_ts = int(datetime(prev_day.year, prev_day.month, prev_day.day, 15, 25, tzinfo=IST).timestamp())
            aligned_ts = (close_ts // step_sec) * step_sec
            cur_dt = datetime.fromtimestamp(aligned_ts, tz=IST)
    times.reverse()
    return times


def _generate_candles_for_tf(
    seed_key: str,
    end_price: float,
    target_pct: float,
    timeframe: str = "5m",
    bars: int = 80,
    base_vol: int = 45000,
) -> Tuple[List[Dict], float]:
    """Generate smooth Brownian-bridge OHLCV candles for any timeframe arriving cleanly at end_price."""
    tf = normalize_timeframe(timeframe)
    rng = _seeded_rng(f"{seed_key}_{tf}")
    bar_times = _nse_bar_times(tf, bars)

    tf_scale = math.sqrt(TIMEFRAME_CONFIG[tf]["seconds"] / 300.0)
    effective_pct = target_pct * (3.5 if tf == "1D" else min(2.0, max(0.45, tf_scale * 0.85)))
    prev_close = round(end_price / (1.0 + effective_pct / 100.0), 2)
    day_prev_close = round(end_price / (1.0 + target_pct / 100.0), 2)

    vol_scale = end_price * 0.0017 * min(3.2, max(0.55, tf_scale))
    raw = [0.0]
    for i in range(1, bars):
        wave = math.sin(i * 0.22 + rng.uniform(-0.15, 0.15)) * (vol_scale * 0.5)
        raw.append(raw[-1] + rng.gauss(0, vol_scale) + wave * 0.25)

    start_val = prev_close * (1.0 + rng.uniform(-0.0012, 0.0012))
    drift_err = (end_price - start_val) - raw[-1]

    closes: List[float] = []
    for i in range(bars):
        frac = i / max(bars - 1, 1)
        val = start_val + raw[i] + drift_err * frac
        closes.append(round(max(1.0, val), 2))
    closes[-1] = round(end_price, 2)

    tf_vol = int(base_vol * max(0.3, TIMEFRAME_CONFIG[tf]["seconds"] / 300.0))
    candles: List[Dict] = []
    prev_c = round(start_val, 2)
    for i, c_val in enumerate(closes):
        o_val = prev_c if i > 0 else round(start_val * (1.0 + rng.uniform(-0.001, 0.001)), 2)
        wick_up = abs(rng.gauss(0, vol_scale * 0.55))
        wick_dn = abs(rng.gauss(0, vol_scale * 0.55))
        h_val = round(max(o_val, c_val) + wick_up, 2)
        l_val = round(max(0.5, min(o_val, c_val) - wick_dn), 2)
        vol = int(tf_vol * rng.uniform(0.55, 1.85) * (1.3 if i < 6 or i > bars - 6 else 1.0))
        candles.append(
            {
                "time": bar_times[i],
                "open": o_val,
                "high": h_val,
                "low": l_val,
                "close": c_val,
                "volume": vol,
            }
        )
        prev_c = c_val

    return candles, day_prev_close


class MarketSimulator:
    """Thread-safe 1-second tick simulator supporting independent chart timeframes & indicators."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rng = random.Random(20261128)

        self.indices_quote: Dict[str, Dict] = {
            "NIFTY 50": {"symbol": "NIFTY 50", "ltp": 24185.40, "anchor": 24185.40, "prev_close": 24061.10, "change": 124.30, "pct": 0.52},
            "BANK NIFTY": {"symbol": "BANK NIFTY", "ltp": 51890.75, "anchor": 51890.75, "prev_close": 51595.65, "change": 295.10, "pct": 0.57},
            "SENSEX": {"symbol": "SENSEX", "ltp": 79645.20, "anchor": 79645.20, "prev_close": 79234.70, "change": 410.50, "pct": 0.52},
        }

        self.nifty_oi_offsets: Dict[Tuple[int, str], int] = {
            (-150, "CE"): 950000,  (-100, "CE"): 1120000, (-50, "CE"): 1580000,
            (0, "CE"):    2140000, (50, "CE"):   4850000, (100, "CE"): 6420000, (150, "CE"): 8210000,
            (-150, "PE"): 9130000, (-100, "PE"): 7490000, (-50, "PE"): 5620000,
            (0, "PE"):    3840000, (50, "PE"):   3210000, (100, "PE"): 2480000, (150, "PE"): 1840000,
        }

        self.stocks: Dict[str, Dict] = {}
        # Cache of (symbol, series_kind, tf) -> candle list updated live every 1s
        self._candles_store: Dict[Tuple[str, str, str], List[Dict]] = {}
        self._init_stocks()

    def _init_stocks(self) -> None:
        preset_pcts = {
            "RELIANCE": 2.45, "TCS": 2.10, "HDFCBANK": 1.85, "INFY": 1.72,
            "ICICIBANK": 1.54, "SBIN": 1.40, "LT": 1.28, "BHARTIARTL": 1.15,
            "TATAMOTORS": 1.02, "AXISBANK": 0.95,
            "INDUSINDBK": -2.65, "TATASTEEL": -2.18, "WIPRO": -1.84, "NTPC": -1.52,
            "POWERGRID": -1.35, "ADANIPORTS": -1.12, "TITAN": -0.96, "MARUTI": -0.84,
            "BAJFINANCE": -0.71, "KOTAKBANK": -0.58,
            "TRENT": 3.12, "HAL": 2.74, "BEL": 2.25, "ZOMATO": 1.92,
            "DIXON": 3.45, "POLYCAB": 2.65, "PERSISTENT": 2.15, "CDSL": 3.80,
            "MCX": 2.95, "BSE": 2.60, "ANGELONE": 2.35, "MAZDOCK": 3.90,
            "COCHINSHIP": 3.15, "RVNL": 2.48, "SUZLON": -2.42, "ASHOKLEY": -1.95,
            "BHEL": -1.78, "IEX": -2.35, "RBLBANK": -2.80, "HFCL": -1.92,
            "BANKBARODA": -1.64, "PNB": -1.45, "CANBK": -1.28, "FEDERALBNK": 1.42,
            "AUBANK": -1.08, "IDFCFIRSTB": -1.55,
            "BAJAJ-AUTO": 1.68, "EICHERMOT": 1.52, "APOLLOHOSP": 1.38, "JSWSTEEL": 1.24,
            "HINDALCO": 1.12, "COALINDIA": 0.92, "ONGC": 0.84, "SHRIRAMFIN": 0.78,
            "ASIANPAINT": -1.92, "NESTLEIND": -1.48, "HINDUNILVR": -1.22, "DRREDDY": -1.04,
            "CIPLA": -0.88, "HEROMOTOCO": -0.76, "TECHM": -0.64, "BPCL": -0.52,
        }
        for sym, meta in STOCK_CATALOG.items():
            rng = _seeded_rng(sym + "_pct")
            pct = preset_pcts.get(sym, round(rng.uniform(-2.7, 2.9), 2))
            ltp = float(meta["price"])
            step = float(meta.get("step") or infer_strike_step(ltp))
            prev_close = round(ltp / (1.0 + pct / 100.0), 2)

            atm_strike = round_to_strike(ltp, step)
            base_opt_prem = max(12.0, round(ltp * 0.016, 2))
            ce_end = max(5.0, round(base_opt_prem * (1.0 + max(-0.45, pct * 0.075)), 2))
            pe_end = max(5.0, round(base_opt_prem * (1.0 - min(0.45, pct * 0.068)), 2))
            ce_prev = round(ce_end / (1.0 + (pct * 6.8) / 100.0), 2)
            pe_prev = round(pe_end / (1.0 + (-pct * 6.2) / 100.0), 2)

            oi_seed = _seeded_rng(sym + "_oi")
            ce_ois = {k: int(oi_seed.uniform(1200000, 3400000) * (1.25 if k > 0 else 0.7)) for k in range(-3, 4)}
            pe_ois = {k: int(oi_seed.uniform(1100000, 3100000) * (1.25 if k < 0 else 0.7)) for k in range(-3, 4)}

            self.stocks[sym] = {
                "symbol": sym,
                "ltp": round(ltp, 2),
                "anchor": round(ltp, 2),
                "prev_close": prev_close,
                "init_pct": pct,
                "change": round(ltp - prev_close, 2),
                "pct": round(((ltp - prev_close) / prev_close) * 100.0, 2),
                "step": step,
                "atm_strike": atm_strike,
                "ce_prev_close": ce_prev,
                "ce_ltp": ce_end,
                "ce_anchor": ce_end,
                "pe_prev_close": pe_prev,
                "pe_ltp": pe_end,
                "pe_anchor": pe_end,
                "ce_ois": ce_ois,
                "pe_ois": pe_ois,
            }

    def _get_or_init_candles(self, symbol: str, kind: str, tf: str) -> List[Dict]:
        tf = normalize_timeframe(tf)
        key = (symbol, kind, tf)
        if key not in self._candles_store:
            st = self.stocks[symbol]
            bars = TIMEFRAME_CONFIG[tf].get("sim_bars", 600)
            if kind == "spot":
                c_list, _ = _generate_candles_for_tf(symbol, st["ltp"], st["pct"], tf, bars=bars, base_vol=42000)
            elif kind == "CE":
                opt_pct = ((st["ce_ltp"] - st["ce_prev_close"]) / max(st["ce_prev_close"], 0.01)) * 100.0
                c_list, _ = _generate_candles_for_tf(f"{symbol}_CE", st["ce_ltp"], opt_pct, tf, bars=bars, base_vol=14000)
            else:
                opt_pct = ((st["pe_ltp"] - st["pe_prev_close"]) / max(st["pe_prev_close"], 0.01)) * 100.0
                c_list, _ = _generate_candles_for_tf(f"{symbol}_PE", st["pe_ltp"], opt_pct, tf, bars=bars, base_vol=12500)
            self._candles_store[key] = c_list
        return self._candles_store[key]

    @staticmethod
    def _update_latest_bar(candles: List[Dict], new_price: float, vol_inc: int) -> None:
        last = candles[-1]
        last["close"] = round(new_price, 2)
        last["high"] = round(max(float(last["high"]), new_price), 2)
        last["low"] = round(min(float(last["low"]), new_price), 2)
        last["volume"] = int(last["volume"]) + vol_inc

    @staticmethod
    def _option_price_for_strike(spot: float, strike: float, opt_type: str, base_atm_prem: float, step: float) -> float:
        if opt_type == "CE":
            intrinsic = max(0.0, spot - strike)
        else:
            intrinsic = max(0.0, strike - spot)
        dist = abs(strike - spot) / max(step, 1.0)
        time_val = base_atm_prem * math.exp(-0.34 * dist)
        return round(max(1.5, intrinsic + time_val), 2)

    def tick(self) -> None:
        """Advance all prices, cached timeframe candles, and OIs by 1 second."""
        with self._lock:
            nifty_q = self.indices_quote["NIFTY 50"]
            pull_n = (nifty_q["anchor"] - nifty_q["ltp"]) / nifty_q["anchor"] * 0.08
            nifty_delta = pull_n + self._rng.gauss(0.0, 0.00018)

            for name, q in self.indices_quote.items():
                pull = (q["anchor"] - q["ltp"]) / q["anchor"] * 0.08
                dp = nifty_delta if name == "NIFTY 50" else (nifty_delta * 0.8 + pull + self._rng.gauss(0.0, 0.00015))
                new_ltp = round(max(100.0, q["ltp"] * (1.0 + dp)), 2)
                q["ltp"] = new_ltp
                q["change"] = round(new_ltp - q["prev_close"], 2)
                q["pct"] = round((q["change"] / q["prev_close"]) * 100.0, 2)

            for k, old_oi in list(self.nifty_oi_offsets.items()):
                self.nifty_oi_offsets[k] = max(250000, old_oi + self._rng.randint(-12000, 16000))

            for sym, st in self.stocks.items():
                pull_s = (st["anchor"] - st["ltp"]) / st["anchor"] * 0.07
                move = pull_s + self._rng.gauss(0.0, 0.00045) + nifty_delta * 0.4
                new_ltp = round(max(5.0, st["ltp"] * (1.0 + move)), 2)
                st["ltp"] = new_ltp
                st["change"] = round(new_ltp - st["prev_close"], 2)
                st["pct"] = round((st["change"] / st["prev_close"]) * 100.0, 2)

                ce_pull = (st["ce_anchor"] - st["ce_ltp"]) / max(st["ce_anchor"], 1.0) * 0.06
                pe_pull = (st["pe_anchor"] - st["pe_ltp"]) / max(st["pe_anchor"], 1.0) * 0.06
                st["ce_ltp"] = max(1.0, round(st["ce_ltp"] * (1.0 + ce_pull + move * 4.2 + self._rng.gauss(0.0, 0.0018)), 2))
                st["pe_ltp"] = max(1.0, round(st["pe_ltp"] * (1.0 + pe_pull - move * 4.0 + self._rng.gauss(0.0, 0.0018)), 2))

                for k in list(st["ce_ois"].keys()):
                    st["ce_ois"][k] = max(150000, st["ce_ois"][k] + self._rng.randint(-8000, 11000))
                    st["pe_ois"][k] = max(150000, st["pe_ois"][k] + self._rng.randint(-8000, 11000))

            # Update latest candle bar for any already-initialized (symbol, kind, tf) series
            for (sym, kind, _tf), c_list in list(self._candles_store.items()):
                st = self.stocks.get(sym)
                if not st:
                    continue
                if kind == "spot":
                    self._update_latest_bar(c_list, st["ltp"], self._rng.randint(250, 1800))
                elif kind == "CE":
                    self._update_latest_bar(c_list, st["ce_ltp"], self._rng.randint(90, 650))
                else:
                    self._update_latest_bar(c_list, st["pe_ltp"], self._rng.randint(90, 650))

    def _build_4col_oc(
        self,
        symbol: str,
        spot_ltp: float,
        step: float,
        base_prem: float,
        ce_ois: Dict[int, int],
        pe_ois: Dict[int, int],
        atm_opt_type: str = "CE",
        atm_ltp_override: Optional[float] = None,
        expiry: str = "Sim",
        lot_size: int = 1,
    ) -> Dict:
        """Build 4-column Option Chain (OTM 3 CE..ATM..OTM 3 PE) with 3-OTM Price & OI sums."""
        atm = round_to_strike(spot_ltp, step)
        rows = []
        ce_otm_oi_sum = 0
        pe_otm_oi_sum = 0
        ce_otm_price_sum = 0.0
        pe_otm_price_sum = 0.0

        for label, k_off, kind in [
            ("OTM 3 CE", 3, "CE"),
            ("OTM 2 CE", 2, "CE"),
            ("OTM 1 CE", 1, "CE"),
            ("ATM", 0, "ATM"),
            ("OTM 1 PE", -1, "PE"),
            ("OTM 2 PE", -2, "PE"),
            ("OTM 3 PE", -3, "PE"),
        ]:
            strike = int(atm) if step >= 1 and atm == int(atm) else round(atm + k_off * step, 2)
            if k_off != 0:
                strike = round(atm + k_off * step, 2)
                if strike == int(strike):
                    strike = int(strike)
            if kind == "CE":
                row_ltp = self._option_price_for_strike(spot_ltp, strike, "CE", base_prem, step)
                row_oi = ce_ois[k_off]
                ce_otm_oi_sum += row_oi
                ce_otm_price_sum += row_ltp
            elif kind == "PE":
                row_ltp = self._option_price_for_strike(spot_ltp, strike, "PE", base_prem, step)
                row_oi = pe_ois[k_off]
                pe_otm_oi_sum += row_oi
                pe_otm_price_sum += row_ltp
            else:
                row_ltp = (
                    atm_ltp_override
                    if atm_ltp_override is not None
                    else self._option_price_for_strike(spot_ltp, strike, atm_opt_type, base_prem, step)
                )
                row_oi = ce_ois[0] if atm_opt_type == "CE" else pe_ois[0]
            rows.append({"type": label, "kind": kind, "strike": strike, "ltp": row_ltp, "oi": int(row_oi)})

        return {
            "symbol": symbol,
            "expiry": expiry,
            "lot_size": lot_size,
            "atm_strike": atm,
            "rows": rows,
            "call_otm3_oi_sum": int(ce_otm_oi_sum),
            "put_otm3_oi_sum": int(pe_otm_oi_sum),
            "call_otm3_price_sum": round(ce_otm_price_sum, 2),
            "put_otm3_price_sum": round(pe_otm_price_sum, 2),
        }

    def get_snapshot(
        self,
        index_name: str = "Nifty 50",
        symbol: str = "RELIANCE",
        side: str = "gainer",
        spot_tf: str = "5m",
        opt_tf: str = "5m",
        spot_candle_type: str = "candles",
        opt_candle_type: str = "candles",
        spot_indicators: Optional[Iterable[str]] = None,
        opt_indicators: Optional[Iterable[str]] = None,
    ) -> Dict:
        """Return a complete UI snapshot payload with custom timeframes, candle types, and indicators."""
        with self._lock:
            idx = resolve_index_name(index_name)
            pool_syms = [s for s in INDEX_CONSTITUENTS[idx] if s in self.stocks]
            pool = [self.stocks[s] for s in pool_syms]

            gainers = sorted(pool, key=lambda x: x["pct"], reverse=True)[:10]
            losers = sorted(pool, key=lambda x: x["pct"])[:10]

            side_norm = "loser" if side == "loser" else "gainer"
            active_list = losers if side_norm == "loser" else gainers

            if symbol not in self.stocks:
                symbol = active_list[0]["symbol"] if active_list else "RELIANCE"
            st = self.stocks[symbol]

            s_tf = normalize_timeframe(spot_tf)
            o_tf = normalize_timeframe(opt_tf)
            s_ct = normalize_candle_type(spot_candle_type)
            o_ct = normalize_candle_type(opt_candle_type)

            spot_raw = self._get_or_init_candles(symbol, "spot", s_tf)
            spot_enriched = enrich_candles_with_indicators(
                [dict(c) for c in spot_raw],
                candle_type=s_ct,
                enabled_indicators=spot_indicators if spot_indicators is not None else ["ema9", "volume", "rsi14"],
            )
            active_strategy = evaluate_915_strategy(spot_raw, side_norm)

            def _sim_rows(items: List[Dict], row_side: str) -> List[Dict]:
                out = []
                for idx_rank, x in enumerate(items, 1):
                    c_list = self._get_or_init_candles(x["symbol"], "spot", s_tf)
                    strat = evaluate_915_strategy(c_list, row_side)
                    out.append({
                        "rank": idx_rank,
                        "symbol": x["symbol"],
                        "ltp": x["ltp"],
                        "pct": x["pct"],
                        "change": x["change"],
                        "star": bool(strat.get("matched")),
                        "strategy": strat,
                    })
                return out

            gainer_rows = _sim_rows(gainers, "gainer")
            loser_rows = _sim_rows(losers, "loser")

            opt_type = "PE" if side_norm == "loser" else "CE"
            opt_raw = self._get_or_init_candles(symbol, opt_type, o_tf)
            opt_prev = st["pe_prev_close"] if opt_type == "PE" else st["ce_prev_close"]
            opt_ltp = st["pe_ltp"] if opt_type == "PE" else st["ce_ltp"]
            opt_pct = round(((opt_ltp - opt_prev) / max(opt_prev, 0.01)) * 100.0, 2)
            opt_enriched = enrich_candles_with_indicators(
                [dict(c) for c in opt_raw],
                candle_type=o_ct,
                enabled_indicators=opt_indicators if opt_indicators is not None else ["volume"],
            )

            # Both Option Chains in identical 4-col format (Type, Strike, LTP, OI + 3-OTM Sums)
            step = st["step"]
            atm = round_to_strike(st["ltp"], step)
            base_prem = max(12.0, st["ltp"] * 0.016)
            stock_oc = self._build_4col_oc(
                symbol=st["symbol"],
                spot_ltp=st["ltp"],
                step=step,
                base_prem=base_prem,
                ce_ois=st["ce_ois"],
                pe_ois=st["pe_ois"],
                atm_opt_type=opt_type,
                atm_ltp_override=opt_ltp,
                expiry="Sim",
                lot_size=1,
            )

            nifty_ltp = self.indices_quote["NIFTY 50"]["ltp"]
            nifty_ce_ois = {k: self.nifty_oi_offsets[(k * 50, "CE")] for k in (0, 1, 2, 3)}
            nifty_pe_ois = {k: self.nifty_oi_offsets[(k * 50, "PE")] for k in (0, -1, -2, -3)}
            nifty_oc = self._build_4col_oc(
                symbol="NIFTY",
                spot_ltp=nifty_ltp,
                step=50.0,
                base_prem=140.0,
                ce_ois=nifty_ce_ois,
                pe_ois=nifty_pe_ois,
                atm_opt_type="CE",
                expiry="Sim",
                lot_size=65,
            )

            return {
                "timestamp": int(time.time()),
                "mode": "simulation",
                "mode_label": "LIVE 1s SIMULATION",
                "indices_header": [
                    {k: v for k, v in self.indices_quote["NIFTY 50"].items() if k != "anchor"},
                    {k: v for k, v in self.indices_quote["BANK NIFTY"].items() if k != "anchor"},
                    {k: v for k, v in self.indices_quote["SENSEX"].items() if k != "anchor"},
                ],
                "available_indices": INDEX_ORDER,
                "available_indices_meta": INDEX_META,
                "selected_index": idx,
                "selected_side": side_norm,
                "selected_symbol": symbol,
                "gainers": gainer_rows,
                "losers": loser_rows,
                "stock_spot": {
                    "symbol": st["symbol"],
                    "ltp": st["ltp"],
                    "change": st["change"],
                    "pct": st["pct"],
                    "timeframe": s_tf,
                    "candle_type": s_ct,
                    "chart": spot_enriched,
                    "strategy": active_strategy,
                },
                "stock_atm_option": {
                    "symbol": st["symbol"],
                    "contract_name": f"{st['symbol']} {int(atm) if atm == int(atm) else atm:,} {opt_type}",
                    "option_type": opt_type,
                    "rule_side": side_norm,
                    "strike": atm,
                    "ltp": opt_ltp,
                    "pct": opt_pct,
                    "timeframe": o_tf,
                    "candle_type": o_ct,
                    "chart": opt_enriched,
                },
                "stock_option_chain": stock_oc,
                "nifty_option_chain": nifty_oc,
            }
