"""Realistic 1-second live market simulator supporting multi-timeframe charts and all 7 NSE indices."""

from __future__ import annotations

import hashlib
import math
import random
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Tuple

from app.config import FNO_SYMBOL_SET, INDEX_CONSTITUENTS, INDEX_META, INDEX_ORDER, STOCK_CATALOG, resolve_index_name
from app.indicators import (
    TIMEFRAME_CONFIG,
    enrich_candles_with_indicators,
    evaluate_915_strategy,
    infer_strike_step,
    normalize_candle_type,
    normalize_timeframe,
    round_to_strike,
)
from app.nifty_signals import (
    build_option_chart_signals,
    evaluate_nifty_ema9_oi_signals,
    resolve_option_trade_from_candles,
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
            bars = TIMEFRAME_CONFIG[tf].get("sim_bars", 600)
            if kind == "index":
                iq = self.indices_quote[symbol]
                c_list, _ = _generate_candles_for_tf(f"IDX_{symbol}", iq["ltp"], iq["pct"], tf, bars=bars, base_vol=180000)
            elif kind in ("NIFTY_CE", "NIFTY_PE"):
                iq = self.indices_quote["NIFTY 50"]
                atm = round_to_strike(iq["ltp"], 50.0)
                opt_t = "CE" if kind == "NIFTY_CE" else "PE"
                prem = self._option_price_for_strike(iq["ltp"], atm, opt_t, 140.0, 50.0)
                opt_pct = iq["pct"] * (3.2 if opt_t == "CE" else -3.0)
                c_list, _ = _generate_candles_for_tf(f"IDX_{kind}_{int(atm)}", prem, opt_pct, tf, bars=bars, base_vol=95000)
            else:
                st = self.stocks[symbol]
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
                if kind == "index":
                    iq = self.indices_quote.get(sym)
                    if iq:
                        self._update_latest_bar(c_list, iq["ltp"], self._rng.randint(1200, 6500))
                    continue
                if kind in ("NIFTY_CE", "NIFTY_PE"):
                    iq = self.indices_quote.get("NIFTY 50")
                    if iq:
                        atm = round_to_strike(iq["ltp"], 50.0)
                        opt_t = "CE" if kind == "NIFTY_CE" else "PE"
                        prem = self._option_price_for_strike(iq["ltp"], atm, opt_t, 140.0, 50.0)
                        self._update_latest_bar(c_list, prem, self._rng.randint(900, 4200))
                    continue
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
            "has_data": True,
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
        index_name: str = "NIFTY F&O",
        symbol: str = "RELIANCE",
        side: str = "gainer",
        spot_tf: str = "5m",
        opt_tf: str = "5m",
        spot_candle_type: str = "candles",
        opt_candle_type: str = "candles",
        spot_indicators: Optional[Iterable[str]] = None,
        opt_indicators: Optional[Iterable[str]] = None,
        terminal: str = "all",
        nifty_tf: str = "1m",
        nifty_candle_type: str = "candles",
        nifty_indicators: Optional[Iterable[str]] = None,
        nifty_opt_tf: str = "1m",
        nifty_opt_candle_type: str = "candles",
        nifty_opt_indicators: Optional[Iterable[str]] = None,
        nifty_view_dir: str = "auto",
        nifty_view_target: float = 0.0,
    ) -> Dict:
        """Return a complete UI snapshot payload with custom timeframes, candle types, and indicators."""
        with self._lock:
            term_norm = "1" if str(terminal) == "1" else ("2" if str(terminal) == "2" else "all")
            need_t1 = term_norm in ("1", "all")
            n_tf = normalize_timeframe(nifty_tf)
            n_ct = normalize_candle_type(nifty_candle_type)
            no_tf = normalize_timeframe(nifty_opt_tf)
            no_ct = normalize_candle_type(nifty_opt_candle_type)
            nv_dir = "up" if str(nifty_view_dir).lower() == "up" else ("down" if str(nifty_view_dir).lower() == "down" else "auto")
            try:
                nv_tgt = float(nifty_view_target or 0.0)
            except (TypeError, ValueError):
                nv_tgt = 0.0
            if nv_tgt < 0:
                nv_tgt = 0.0
            idx = resolve_index_name(index_name)
            side_norm = "loser" if side == "loser" else "gainer"

            idx_hdr = [
                {k: v for k, v in self.indices_quote["NIFTY 50"].items() if k != "anchor"},
                {k: v for k, v in self.indices_quote["BANK NIFTY"].items() if k != "anchor"},
                {k: v for k, v in self.indices_quote["SENSEX"].items() if k != "anchor"},
            ]

            nifty_index_payload = None
            nifty_oc = None
            nifty_atm_option_payload = None
            if need_t1:
                nifty_q = self.indices_quote["NIFTY 50"]
                nifty_raw = self._get_or_init_candles("NIFTY 50", "index", n_tf)
                nifty_inds = list(nifty_indicators) if nifty_indicators is not None else ["ema9", "volume"]
                nifty_enriched = enrich_candles_with_indicators(
                    [dict(c) for c in nifty_raw],
                    candle_type=n_ct,
                    enabled_indicators=nifty_inds,
                )
                nifty_index_payload = {
                    "symbol": "NIFTY 50",
                    "ltp": nifty_q["ltp"],
                    "change": nifty_q["change"],
                    "pct": nifty_q["pct"],
                    "timeframe": n_tf,
                    "candle_type": n_ct,
                    "chart": nifty_enriched,
                }
                nifty_ce_ois = {k: self.nifty_oi_offsets[(k * 50, "CE")] for k in (0, 1, 2, 3)}
                nifty_pe_ois = {k: self.nifty_oi_offsets[(k * 50, "PE")] for k in (0, -1, -2, -3)}
                nifty_oc = self._build_4col_oc(
                    symbol="NIFTY",
                    spot_ltp=nifty_q["ltp"],
                    step=50.0,
                    base_prem=140.0,
                    ce_ois=nifty_ce_ois,
                    pe_ois=nifty_pe_ois,
                    atm_opt_type="CE",
                    expiry="Sim",
                    lot_size=65,
                )
                sim_oi_map = {}
                sim_ce_base = float(nifty_oc["call_otm3_oi_sum"])
                sim_pe_base = float(nifty_oc["put_otm3_oi_sum"])
                for idx_c, c_bar in enumerate(nifty_raw):
                    t_c = int(c_bar["time"])
                    is_up_bar = float(c_bar["close"]) >= float(c_bar["open"])
                    if idx_c == len(nifty_raw) - 1:
                        sim_oi_map[t_c] = (sim_ce_base, sim_pe_base)
                    elif is_up_bar:
                        sim_oi_map[t_c] = (sim_ce_base * 0.85, sim_pe_base * 1.15)
                    else:
                        sim_oi_map[t_c] = (sim_ce_base * 1.15, sim_pe_base * 0.85)
                nifty_sigs = evaluate_nifty_ema9_oi_signals(
                    nifty_raw,
                    sim_oi_map,
                    timeframe=n_tf,
                    is_market_open=True,
                    oi_status={"loaded": len(nifty_raw), "total": len(nifty_raw), "ready": True, "expiry": "Sim"},
                    view_dir=nv_dir,
                    view_target=(nv_tgt if nv_tgt > 0 else None),
                )
                nifty_index_payload["signals"] = nifty_sigs

                if nv_dir == "up":
                    n_opt_side = "LONG"
                    n_opt_source = "active" if nifty_sigs.get("active_trade") else ("forming" if nifty_sigs.get("forming_signal") else "view_up")
                    n_opt_ref_spot = float(nifty_sigs["active_trade"]["entry"]) if nifty_sigs.get("active_trade") else float(nifty_q["ltp"])
                elif nv_dir == "down":
                    n_opt_side = "SHORT"
                    n_opt_source = "active" if nifty_sigs.get("active_trade") else ("forming" if nifty_sigs.get("forming_signal") else "view_down")
                    n_opt_ref_spot = float(nifty_sigs["active_trade"]["entry"]) if nifty_sigs.get("active_trade") else float(nifty_q["ltp"])
                elif nifty_sigs.get("active_trade"):
                    n_opt_side = nifty_sigs["active_trade"]["side"]
                    n_opt_source = "active"
                    n_opt_ref_spot = float(nifty_sigs["active_trade"]["entry"])
                elif nifty_sigs.get("forming_signal"):
                    n_opt_side = nifty_sigs["forming_signal"]["side"]
                    n_opt_source = "forming"
                    n_opt_ref_spot = float(nifty_q["ltp"])
                elif nifty_sigs.get("latest_signal"):
                    n_opt_side = nifty_sigs["latest_signal"]["side"]
                    n_opt_source = "latest"
                    n_opt_ref_spot = float(nifty_q["ltp"])
                else:
                    n_opt_side = "SHORT" if nifty_oc["call_otm3_oi_sum"] > nifty_oc["put_otm3_oi_sum"] else "LONG"
                    n_opt_source = "oi_bias"
                    n_opt_ref_spot = float(nifty_q["ltp"])

                n_opt_type = "CE" if n_opt_side == "LONG" else "PE"
                n_atm_base = round_to_strike(n_opt_ref_spot, 50.0)
                n_opt_atm = n_atm_base - 50.0 if n_opt_type == "CE" else n_atm_base + 50.0
                n_opt_kind = "NIFTY_CE" if n_opt_type == "CE" else "NIFTY_PE"
                n_opt_raw = self._get_or_init_candles("NIFTY 50", n_opt_kind, no_tf)
                no_inds = list(nifty_opt_indicators) if nifty_opt_indicators is not None else ["ema9", "volume"]
                n_opt_enriched = enrich_candles_with_indicators(
                    [dict(c) for c in n_opt_raw],
                    candle_type=no_ct,
                    enabled_indicators=no_inds,
                )
                n_opt_ltp = self._option_price_for_strike(nifty_q["ltp"], n_opt_atm, n_opt_type, 140.0, 50.0)
                n_opt_pct = round(nifty_q["pct"] * (3.2 if n_opt_type == "CE" else -3.0), 2)
                n_contract_label = f"NIFTY {int(n_opt_atm):,} {n_opt_type}"
                n_opt_sigs = build_option_chart_signals(
                    nifty_sigs,
                    n_opt_raw,
                    contract_name=n_contract_label,
                    strike=float(n_opt_atm),
                    opt_type=n_opt_type,
                    lot_size=65,
                    timeframe=no_tf,
                    is_market_open=True,
                )
                nifty_atm_option_payload = {
                    "has_data": True,
                    "symbol": "NIFTY",
                    "contract_name": n_contract_label,
                    "expiry": "Sim",
                    "option_type": n_opt_type,
                    "signal_side": n_opt_side,
                    "signal_source": n_opt_source,
                    "strike": n_opt_atm,
                    "lot_size": 65,
                    "ltp": n_opt_ltp,
                    "change": 0.0,
                    "pct": n_opt_pct,
                    "timeframe": no_tf,
                    "candle_type": no_ct,
                    "chart": n_opt_enriched,
                    "signals": n_opt_sigs,
                }

            if term_norm == "1":
                return {
                    "timestamp": int(time.time()),
                    "mode": "simulation",
                    "mode_label": "LIVE 1s SIMULATION",
                    "terminal": "1",
                    "indices_header": idx_hdr,
                    "available_indices": INDEX_ORDER,
                    "available_indices_meta": INDEX_META,
                    "selected_index": idx,
                    "selected_side": side_norm,
                    "nifty_index": nifty_index_payload,
                    "nifty_atm_option": nifty_atm_option_payload,
                    "nifty_option_chain": nifty_oc,
                }

            pool_syms = [s for s in INDEX_CONSTITUENTS[idx] if s in self.stocks]
            pool = [self.stocks[s] for s in pool_syms]

            gainers = sorted(pool, key=lambda x: x["pct"], reverse=True)
            losers = sorted(pool, key=lambda x: x["pct"])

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
                    sym_i = x["symbol"]
                    c_list = self._get_or_init_candles(sym_i, "spot", s_tf)
                    strat = dict(evaluate_915_strategy(c_list, row_side))
                    if strat.get("matched"):
                        st_obj = self.stocks.get(sym_i)
                        has_fno_i = sym_i in FNO_SYMBOL_SET and st_obj is not None
                        if has_fno_i:
                            ce_oi = int(sum(st_obj["ce_ois"].get(k, 0) for k in (1, 2, 3)))
                            pe_oi = int(sum(st_obj["pe_ois"].get(k, 0) for k in (-1, -2, -3)))
                            has_oi = (ce_oi > 0) or (pe_oi > 0)
                            oi_ok = has_oi and ((ce_oi > pe_oi) if row_side == "loser" else (pe_oi > ce_oi))
                        else:
                            ce_oi = 0
                            pe_oi = 0
                            oi_ok = False
                        stars = 2 if oi_ok else 1
                        strat["stars"] = stars
                        strat["double_star"] = (stars == 2)
                        strat["oi_confirmed"] = oi_ok
                        strat["has_fno"] = has_fno_i
                        strat["call_otm3_oi_sum"] = ce_oi
                        strat["put_otm3_oi_sum"] = pe_oi
                    else:
                        stars = 0
                        strat["stars"] = 0
                        strat["double_star"] = False
                        strat["oi_confirmed"] = False
                    out.append({
                        "rank": idx_rank,
                        "symbol": sym_i,
                        "ltp": x["ltp"],
                        "pct": x["pct"],
                        "change": x["change"],
                        "star": stars >= 1,
                        "double_star": stars == 2,
                        "stars": stars,
                        "strategy": strat,
                    })
                out.sort(key=lambda r: -int(r.get("stars", 0)))
                for rank_num, r in enumerate(out, 1):
                    r["rank"] = rank_num
                return out

            gainer_rows = _sim_rows(gainers, "gainer")
            loser_rows = _sim_rows(losers, "loser")

            opt_type = "PE" if side_norm == "loser" else "CE"
            has_fno = symbol in FNO_SYMBOL_SET
            step = st["step"]
            atm = round_to_strike(st["ltp"], step)

            if has_fno:
                opt_raw = self._get_or_init_candles(symbol, opt_type, o_tf)
                opt_prev = st["pe_prev_close"] if opt_type == "PE" else st["ce_prev_close"]
                opt_ltp = st["pe_ltp"] if opt_type == "PE" else st["ce_ltp"]
                opt_pct = round(((opt_ltp - opt_prev) / max(opt_prev, 0.01)) * 100.0, 2)
                opt_enriched = enrich_candles_with_indicators(
                    [dict(c) for c in opt_raw],
                    candle_type=o_ct,
                    enabled_indicators=opt_indicators if opt_indicators is not None else ["volume"],
                )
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
                stock_opt_payload = {
                    "has_data": True,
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
                }
            else:
                stock_oc = {
                    "has_data": False,
                    "symbol": st["symbol"],
                    "expiry": "--",
                    "lot_size": 1,
                    "atm_strike": 0,
                    "rows": [],
                    "call_otm3_oi_sum": 0,
                    "put_otm3_oi_sum": 0,
                    "call_otm3_price_sum": 0.0,
                    "put_otm3_price_sum": 0.0,
                }
                stock_opt_payload = {
                    "has_data": False,
                    "symbol": st["symbol"],
                    "contract_name": "No Data",
                    "option_type": opt_type,
                    "rule_side": side_norm,
                    "strike": 0,
                    "ltp": 0.0,
                    "pct": 0.0,
                    "timeframe": o_tf,
                    "candle_type": o_ct,
                    "chart": {"candles": [], "volume": [], "latest": {}},
                }

            active_strategy = dict(active_strategy)
            if active_strategy.get("matched"):
                ce_oi = int(stock_oc.get("call_otm3_oi_sum", 0) or 0)
                pe_oi = int(stock_oc.get("put_otm3_oi_sum", 0) or 0)
                has_oc_oi = bool(stock_oc.get("has_data")) and ((ce_oi > 0) or (pe_oi > 0))
                oi_ok = has_oc_oi and ((ce_oi > pe_oi) if side_norm == "loser" else (pe_oi > ce_oi))
                active_strategy["stars"] = 2 if oi_ok else 1
                active_strategy["double_star"] = oi_ok
                active_strategy["oi_confirmed"] = oi_ok
                active_strategy["has_fno"] = bool(stock_oc.get("has_data"))
                active_strategy["call_otm3_oi_sum"] = ce_oi
                active_strategy["put_otm3_oi_sum"] = pe_oi
            else:
                active_strategy["stars"] = 0
                active_strategy["double_star"] = False
                active_strategy["oi_confirmed"] = False

            payload = {
                "timestamp": int(time.time()),
                "mode": "simulation",
                "mode_label": "LIVE 1s SIMULATION",
                "terminal": term_norm,
                "indices_header": idx_hdr,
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
                "stock_atm_option": stock_opt_payload,
                "stock_option_chain": stock_oc,
            }
            if need_t1:
                payload["nifty_index"] = nifty_index_payload
                payload["nifty_atm_option"] = nifty_atm_option_payload
                payload["nifty_option_chain"] = nifty_oc
            return payload

    def get_paper_feed(self) -> Dict:
        """Pure-RAM read-only feed for Paper Trading Auto-Bot in Simulation mode."""
        now_ist = datetime.now(IST)
        stock_ltps: Dict[str, float] = {}
        stock_options: Dict[str, Dict] = {}
        nifty_options: Dict[str, Dict] = {}
        stock_matches: List[Dict] = []

        with self._lock:
            nifty_ltp = float(self.indices_quote.get("NIFTY 50", {}).get("ltp") or 0.0)
            if nifty_ltp > 0:
                n_atm = round_to_strike(nifty_ltp, 50.0)
                for ot in ("CE", "PE"):
                    itm_st = n_atm - 50.0 if ot == "CE" else n_atm + 50.0
                    n_lbl = int(itm_st) if float(itm_st).is_integer() else itm_st
                    intr = max(0.0, (nifty_ltp - itm_st) if ot == "CE" else (itm_st - nifty_ltp))
                    prem = round(max(12.0, intr + 125.0 + (nifty_ltp % 17.0) * 0.4), 2)
                    c_name = f"NIFTY {n_lbl} {ot}"
                    info = {"contract_name": c_name, "strike": float(itm_st), "option_type": ot, "ltp": prem, "lot_size": 65}
                    nifty_options[ot] = info
                    stock_options[f"CONTRACT:{c_name}"] = info

            sorted_g = sorted(self.stocks.values(), key=lambda x: x["pct"], reverse=True)
            sorted_l = sorted(self.stocks.values(), key=lambda x: x["pct"])
            for st in self.stocks.values():
                sym = st["symbol"]
                ltp = float(st["ltp"])
                stock_ltps[sym] = ltp
                if sym in FNO_SYMBOL_SET:
                    step = infer_strike_step(ltp)
                    atm = round_to_strike(ltp, step)
                    s_lbl = int(atm) if float(atm).is_integer() else atm
                    for ot in ("CE", "PE"):
                        intr = max(0.0, (ltp - atm) if ot == "CE" else (atm - ltp))
                        prem = round(max(1.5, intr + ltp * 0.015), 2)
                        c_name = f"{sym} {s_lbl} {ot}"
                        info = {"contract_name": c_name, "strike": float(atm), "option_type": ot, "ltp": prem, "lot_size": 250}
                        stock_options[f"{sym}:{ot}"] = info
                        stock_options[f"CONTRACT:{c_name}"] = info

            # Deterministic simulation matches on top gainers/losers for demo/weekend testing
            for idx_m, st in enumerate(sorted_g[:3]):
                stock_matches.append({
                    "symbol": st["symbol"],
                    "side": "gainer",
                    "stars": 2 if idx_m == 0 else 1,
                    "ltp": float(st["ltp"]),
                })
            for idx_m, st in enumerate(sorted_l[:2]):
                stock_matches.append({
                    "symbol": st["symbol"],
                    "side": "loser",
                    "stars": 2 if idx_m == 0 else 1,
                    "ltp": float(st["ltp"]),
                })

            nifty_sig = {
                "side": "LONG" if float(self.indices_quote.get("NIFTY 50", {}).get("pct") or 0.0) >= 0 else "SHORT",
                "time": int(now_ist.timestamp()) // 300 * 300,
                "entry": nifty_ltp,
                "sl": round(nifty_ltp - 25.0, 2) if float(self.indices_quote.get("NIFTY 50", {}).get("pct") or 0.0) >= 0 else round(nifty_ltp + 25.0, 2),
                "target": round(nifty_ltp + 50.0, 2) if float(self.indices_quote.get("NIFTY 50", {}).get("pct") or 0.0) >= 0 else round(nifty_ltp - 50.0, 2),
            }

        return {
            "mode": "simulation",
            "market_open": True,
            "nifty_ltp": nifty_ltp,
            "nifty_options": nifty_options,
            "nifty_signal": nifty_sig,
            "nifty_signals_active": [nifty_sig],
            "stock_ltps": stock_ltps,
            "stock_options": stock_options,
            "stock_matches": stock_matches,
        }

    def build_today_nifty_itm_option_trades(self, auto_sq_hhmm=(15, 15)):
        """Replay simulated today's Nifty 1m signals onto simulated ITM option 1m candles."""
        now_ist = datetime.now(IST)
        with self._lock:
            nifty_raw = [dict(c) for c in self._get_or_init_candles("NIFTY 50", "index", "1m")]
            ce_raw = [dict(c) for c in self._get_or_init_candles("NIFTY 50", "NIFTY_CE", "1m")]
            pe_raw = [dict(c) for c in self._get_or_init_candles("NIFTY 50", "NIFTY_PE", "1m")]
            nifty_ce_ois = {k: self.nifty_oi_offsets[(k * 50, "CE")] for k in (0, 1, 2, 3)}
            nifty_pe_ois = {k: self.nifty_oi_offsets[(k * 50, "PE")] for k in (0, -1, -2, -3)}
        sim_ce = float(sum(nifty_ce_ois[k] for k in (1, 2, 3)))
        sim_pe = float(sum(nifty_pe_ois[k] for k in (-1, -2, -3)))
        sim_oi_map = {
            int(b["time"]): ((sim_ce * 0.85, sim_pe * 1.15) if float(b["close"]) >= float(b["open"]) else (sim_ce * 1.15, sim_pe * 0.85))
            for b in nifty_raw
        }
        sigs = evaluate_nifty_ema9_oi_signals(nifty_raw, sim_oi_map, timeframe="1m", is_market_open=True)
        today_date = str((sigs.get("stats") or {}).get("today_date") or now_ist.date().isoformat())
        resolved = []
        for sig in sigs.get("signals") or []:
            ot = "CE" if sig["side"] == "LONG" else "PE"
            atm = round_to_strike(float(sig["entry"]), 50.0)
            itm_st = atm - 50.0 if ot == "CE" else atm + 50.0
            c_name = f"NIFTY {int(itm_st)} {ot}"
            tr = resolve_option_trade_from_candles(
                sig, ce_raw if ot == "CE" else pe_raw, c_name, float(itm_st), ot,
                lot_size=65, auto_sq_hhmm=auto_sq_hhmm, is_market_open=True,
            )
            if tr:
                resolved.append(tr)
        return today_date, resolved
