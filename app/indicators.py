"""Technical indicators (EMA, VWAP, Supertrend, Bollinger Bands, RSI, Heikin Ashi) and timeframes."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Set

IST = timezone(timedelta(hours=5, minutes=30))

TIMEFRAME_CONFIG: Dict[str, Dict] = {
    "1m":  {"seconds": 60,    "smartapi": "ONE_MINUTE",     "lookback_days": 7, "sim_bars": 450, "label": "1m"},
    "3m":  {"seconds": 180,   "smartapi": "THREE_MINUTE",   "lookback_days": 7, "sim_bars": 360, "label": "3m"},
    "5m":  {"seconds": 300,   "smartapi": "FIVE_MINUTE",    "lookback_days": 7, "sim_bars": 375, "label": "5m"},
    "10m": {"seconds": 600,   "smartapi": "TEN_MINUTE",     "lookback_days": 7, "sim_bars": 190, "label": "10m"},
    "15m": {"seconds": 900,   "smartapi": "FIFTEEN_MINUTE", "lookback_days": 7, "sim_bars": 125, "label": "15m"},
    "30m": {"seconds": 1800,  "smartapi": "THIRTY_MINUTE",  "lookback_days": 7, "sim_bars": 65,  "label": "30m"},
    "1H":  {"seconds": 3600,  "smartapi": "ONE_HOUR",       "lookback_days": 7, "sim_bars": 35,  "label": "1H"},
    "1D":  {"seconds": 86400, "smartapi": "ONE_DAY",        "lookback_days": 7, "sim_bars": 7,   "label": "1D"},
}

CANDLE_TYPES: List[str] = ["candles", "hollow", "heikin_ashi", "bars", "line", "area"]
AVAILABLE_INDICATORS: List[str] = ["ema9", "ema20", "ema50", "vwap", "supertrend", "bb", "volume", "rsi14"]


def normalize_timeframe(tf: str) -> str:
    return tf if tf in TIMEFRAME_CONFIG else "5m"


def normalize_candle_type(ct: str) -> str:
    return ct if ct in CANDLE_TYPES else "candles"


def round_to_strike(price: float, step: float) -> float:
    """Round spot price to the nearest option strike interval."""
    if step <= 0:
        return round(price, 2)
    return round(round(price / step) * step, 2)


def infer_strike_step(price: float) -> float:
    """Estimate standard NSE F&O strike step when not explicitly configured."""
    if price < 100:
        return 1.0
    if price < 250:
        return 2.5
    if price < 600:
        return 5.0
    if price < 1500:
        return 10.0
    if price < 3800:
        return 20.0
    if price < 8500:
        return 50.0
    return 100.0


def compute_heikin_ashi(candles: List[Dict]) -> List[Dict]:
    """Convert OHLCV candles into genuine Heikin-Ashi OHLCV candles."""
    if not candles:
        return []
    ha: List[Dict] = []
    prev_ha_open = (float(candles[0]["open"]) + float(candles[0]["close"])) / 2.0
    prev_ha_close = (
        float(candles[0]["open"]) + float(candles[0]["high"]) + float(candles[0]["low"]) + float(candles[0]["close"])
    ) / 4.0

    for i, c in enumerate(candles):
        o = float(c["open"])
        h = float(c["high"])
        l = float(c["low"])
        cl = float(c["close"])
        ha_close = (o + h + l + cl) / 4.0
        ha_open = (o + cl) / 2.0 if i == 0 else (prev_ha_open + prev_ha_close) / 2.0
        ha_high = max(h, ha_open, ha_close)
        ha_low = min(l, ha_open, ha_close)
        ha.append(
            {
                "time": int(c["time"]),
                "open": round(ha_open, 2),
                "high": round(ha_high, 2),
                "low": round(ha_low, 2),
                "close": round(ha_close, 2),
                "volume": int(c.get("volume", 0)),
            }
        )
        prev_ha_open = ha_open
        prev_ha_close = ha_close
    return ha


def compute_ema(closes: List[float], period: int = 9) -> List[Optional[float]]:
    """Calculate Exponential Moving Average (EMA) matching TradingView formula."""
    n = len(closes)
    if n == 0:
        return []
    result: List[Optional[float]] = [None] * n
    if n < period:
        ema = closes[0]
        k = 2.0 / (period + 1.0)
        for i, c in enumerate(closes):
            ema = c * k + ema * (1.0 - k)
            result[i] = round(ema, 2)
        return result

    sma = sum(closes[:period]) / period
    result[period - 1] = round(sma, 2)
    ema = sma
    k = 2.0 / (period + 1.0)
    for i in range(period, n):
        ema = closes[i] * k + ema * (1.0 - k)
        result[i] = round(ema, 2)
    return result


def compute_vwap(candles: List[Dict]) -> List[Optional[float]]:
    """Calculate intraday VWAP resetting per IST trading session date."""
    out: List[Optional[float]] = []
    cur_date = None
    cum_pv = 0.0
    cum_v = 0.0
    for c in candles:
        dt = datetime.fromtimestamp(int(c["time"]), tz=IST).date()
        if dt != cur_date:
            cur_date = dt
            cum_pv = 0.0
            cum_v = 0.0
        tp = (float(c["high"]) + float(c["low"]) + float(c["close"])) / 3.0
        vol = max(float(c.get("volume", 0)), 1.0)
        cum_pv += tp * vol
        cum_v += vol
        out.append(round(cum_pv / cum_v, 2))
    return out


def compute_bollinger_bands(closes: List[float], period: int = 20, mult: float = 2.0) -> Dict[str, List[Optional[float]]]:
    """Calculate Bollinger Bands (upper, middle SMA, lower)."""
    n = len(closes)
    upper: List[Optional[float]] = [None] * n
    mid: List[Optional[float]] = [None] * n
    lower: List[Optional[float]] = [None] * n
    if n < period:
        return {"upper": upper, "middle": mid, "lower": lower}

    for i in range(period - 1, n):
        window = closes[i - period + 1 : i + 1]
        mean = sum(window) / period
        var = sum((x - mean) ** 2 for x in window) / period
        std = math.sqrt(var)
        mid[i] = round(mean, 2)
        upper[i] = round(mean + mult * std, 2)
        lower[i] = round(mean - mult * std, 2)
    return {"upper": upper, "middle": mid, "lower": lower}


def compute_supertrend(candles: List[Dict], period: int = 10, multiplier: float = 3.0) -> List[Dict]:
    """Calculate Supertrend (10, 3) returning series points with bullish/bearish color."""
    n = len(candles)
    if n == 0:
        return []
    trs: List[float] = []
    for i, c in enumerate(candles):
        h = float(c["high"])
        l = float(c["low"])
        if i == 0:
            trs.append(h - l)
        else:
            pc = float(candles[i - 1]["close"])
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))

    atrs: List[Optional[float]] = [None] * n
    if n >= period:
        atr = sum(trs[:period]) / period
        atrs[period - 1] = atr
        for i in range(period, n):
            atr = ((atr * (period - 1)) + trs[i]) / period
            atrs[i] = atr

    final_upper = [0.0] * n
    final_lower = [0.0] * n
    direction = [1] * n
    points: List[Dict] = []

    for i, c in enumerate(candles):
        t = int(c["time"])
        atr_v = atrs[i]
        if atr_v is None:
            points.append({"time": t})
            continue

        hl2 = (float(c["high"]) + float(c["low"])) / 2.0
        basic_u = hl2 + multiplier * atr_v
        basic_l = hl2 - multiplier * atr_v
        close_i = float(c["close"])

        if i == period - 1:
            final_upper[i] = basic_u
            final_lower[i] = basic_l
            direction[i] = 1 if close_i >= hl2 else -1
        else:
            prev_c = float(candles[i - 1]["close"])
            final_upper[i] = basic_u if (basic_u < final_upper[i - 1] or prev_c > final_upper[i - 1]) else final_upper[i - 1]
            final_lower[i] = basic_l if (basic_l > final_lower[i - 1] or prev_c < final_lower[i - 1]) else final_lower[i - 1]

            prev_dir = direction[i - 1]
            if prev_dir == -1 and close_i > final_upper[i]:
                direction[i] = 1
            elif prev_dir == 1 and close_i < final_lower[i]:
                direction[i] = -1
            else:
                direction[i] = prev_dir

        val = round(final_lower[i] if direction[i] == 1 else final_upper[i], 2)
        color = "#089981" if direction[i] == 1 else "#f23645"
        points.append({"time": t, "value": val, "color": color})

    return points, (direction[-1] if direction else None)


def compute_rsi(closes: List[float], period: int = 14) -> List[Optional[float]]:
    """Calculate Wilder's Relative Strength Index (RSI) on closing prices."""
    n = len(closes)
    if n <= period:
        return [None] * n

    result: List[Optional[float]] = [None] * n
    gains: List[float] = []
    losses: List[float] = []
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    def _rsi_val(ag: float, al: float) -> float:
        if al == 0:
            return 100.0 if ag > 0 else 50.0
        rs = ag / al
        return round(100.0 - (100.0 / (1.0 + rs)), 2)

    result[period] = _rsi_val(avg_gain, avg_loss)
    for i in range(period + 1, n):
        diff = closes[i] - closes[i - 1]
        gain = max(diff, 0.0)
        loss = max(-diff, 0.0)
        avg_gain = ((avg_gain * (period - 1)) + gain) / period
        avg_loss = ((avg_loss * (period - 1)) + loss) / period
        result[i] = _rsi_val(avg_gain, avg_loss)

    return result


def _to_line_points(candles: List[Dict], values: List[Optional[float]]) -> List[Dict]:
    pts: List[Dict] = []
    for c, v in zip(candles, values):
        t = int(c["time"])
        pts.append({"time": t, "value": v} if v is not None else {"time": t})
    return pts


def evaluate_915_strategy(candles: List[Dict], side: str = "gainer") -> Dict:
    """
    Evaluate 09:15 IST first-candle 9 EMA + Previous-Day-High Volume + Candle Color strategy.

    - Gainer / Buy (bullish): Today's 09:15 candle is Green (close > open),
      Low touches 9 EMA or crosses above 9 EMA from below,
      AND 09:15 candle volume > previous trading day's highest single-candle volume.
    - Loser / Sell (bearish mirror): Today's 09:15 candle is Red (close < open),
      High touches 9 EMA or crosses below 9 EMA from above,
      AND 09:15 candle volume > previous trading day's highest single-candle volume.
    """
    empty_res = {
        "matched": False,
        "side": side,
        "ema_ok": False,
        "vol_ok": False,
        "color_ok": False,
        "candle_color": "",
        "reason": "Insufficient data",
    }
    if not candles or len(candles) < 12:
        return empty_res

    day_dates: List = []
    date_by_idx: List = []
    for c in candles:
        d = datetime.fromtimestamp(int(c["time"]), tz=IST).date()
        date_by_idx.append(d)
        if not day_dates or day_dates[-1] != d:
            day_dates.append(d)

    if len(day_dates) < 2:
        return empty_res

    prev_date = day_dates[-2]
    curr_date = day_dates[-1]
    prev_vols = [int(c.get("volume", 0)) for c, d in zip(candles, date_by_idx) if d == prev_date]
    if not prev_vols:
        return empty_res
    prev_max_vol = max(prev_vols)

    first_idx = next((i for i, d in enumerate(date_by_idx) if d == curr_date), None)
    if first_idx is None:
        return empty_res

    closes = [float(c["close"]) for c in candles[: first_idx + 1]]
    emas = compute_ema(closes, 9)
    ema = emas[first_idx]
    if ema is None:
        return empty_res

    first_bar = candles[first_idx]
    o = float(first_bar["open"])
    h = float(first_bar["high"])
    l = float(first_bar["low"])
    cl = float(first_bar["close"])
    first_vol = int(first_bar.get("volume", 0))
    first_dt = datetime.fromtimestamp(int(first_bar["time"]), tz=IST)

    prev_close = float(candles[first_idx - 1]["close"]) if first_idx > 0 else None
    prev_ema = emas[first_idx - 1] if first_idx > 0 else None
    tol = max(0.05, float(ema) * 0.0005)

    if side == "loser":
        touched = abs(h - ema) <= tol or (l <= ema <= h and cl <= ema + tol)
        crossed = (o >= ema - tol and cl < ema) or (
            prev_close is not None and prev_ema is not None and prev_close > prev_ema and h >= ema - tol and cl < ema
        )
    else:
        touched = abs(l - ema) <= tol or (l <= ema <= h and cl >= ema - tol)
        crossed = (o <= ema + tol and cl > ema) or (
            prev_close is not None and prev_ema is not None and prev_close < prev_ema and l <= ema + tol and cl > ema
        )

    ema_ok = bool(touched or crossed)
    vol_ok = prev_max_vol > 0 and first_vol > prev_max_vol
    candle_color = "green" if cl > o else ("red" if cl < o else "doji")
    color_ok = (cl < o) if side == "loser" else (cl > o)
    matched = bool(ema_ok and vol_ok and color_ok)
    vol_ratio = round(first_vol / prev_max_vol, 2) if prev_max_vol > 0 else 0.0

    return {
        "matched": matched,
        "side": side,
        "ema_ok": ema_ok,
        "vol_ok": vol_ok,
        "color_ok": color_ok,
        "candle_color": candle_color,
        "first_time": int(first_bar["time"]),
        "first_date": first_dt.strftime("%d %b %H:%M"),
        "first_date_iso": first_dt.date().isoformat(),
        "first_open": round(o, 2),
        "first_high": round(h, 2),
        "first_low": round(l, 2),
        "first_close": round(cl, 2),
        "first_ema9": round(float(ema), 2),
        "first_volume": first_vol,
        "prev_day_date": prev_date.strftime("%d %b"),
        "prev_day_max_volume": prev_max_vol,
        "vol_ratio": vol_ratio,
    }


def extract_prev_day_baseline(candles: List[Dict], target_date=None) -> Optional[Dict]:
    """Extract previous trading day's closing EMA(9), close, and single-candle Max Volume."""
    if not candles:
        return None
    if target_date is None:
        target_date = datetime.now(IST).date()
    prev_bars = [c for c in candles if datetime.fromtimestamp(int(c["time"]), tz=IST).date() < target_date]
    if len(prev_bars) < 9:
        return None
    prev_date = datetime.fromtimestamp(int(prev_bars[-1]["time"]), tz=IST).date()
    prev_vols = [
        int(c.get("volume", 0))
        for c in prev_bars
        if datetime.fromtimestamp(int(c["time"]), tz=IST).date() == prev_date
    ]
    if not prev_vols:
        return None
    emas = compute_ema([float(c["close"]) for c in prev_bars], 9)
    prev_ema = emas[-1]
    if prev_ema is None:
        return None
    return {
        "prev_day_date": prev_date.strftime("%d %b"),
        "prev_date_iso": prev_date.isoformat(),
        "prev_day_max_volume": int(max(prev_vols)),
        "prev_ema9": float(prev_ema),
        "prev_close": float(prev_bars[-1]["close"]),
    }


def evaluate_915_from_live_bar(baseline: Dict, first_bar: Dict, side: str = "gainer") -> Dict:
    """Evaluate 09:15 strategy at 09:19 IST using pre-warmed baseline + live 09:15 bar OHLCV."""
    prev_ema = float(baseline["prev_ema9"])
    prev_close = float(baseline["prev_close"])
    prev_max_vol = int(baseline["prev_day_max_volume"])

    o = float(first_bar["open"])
    h = float(first_bar["high"])
    l = float(first_bar["low"])
    cl = float(first_bar["close"])
    first_vol = int(first_bar.get("volume", 0))
    first_dt = datetime.fromtimestamp(int(first_bar["time"]), tz=IST)

    # Exact EMA(9) recurrence matching compute_ema(..., 9) when len(prev_bars) >= 9
    ema = round(cl * 0.2 + prev_ema * 0.8, 2)
    tol = max(0.05, float(ema) * 0.0005)

    if side == "loser":
        touched = abs(h - ema) <= tol or (l <= ema <= h and cl <= ema + tol)
        crossed = (o >= ema - tol and cl < ema) or (
            prev_close > prev_ema and h >= ema - tol and cl < ema
        )
    else:
        touched = abs(l - ema) <= tol or (l <= ema <= h and cl >= ema - tol)
        crossed = (o <= ema + tol and cl > ema) or (
            prev_close < prev_ema and l <= ema + tol and cl > ema
        )

    ema_ok = bool(touched or crossed)
    vol_ok = prev_max_vol > 0 and first_vol > prev_max_vol
    candle_color = "green" if cl > o else ("red" if cl < o else "doji")
    color_ok = (cl < o) if side == "loser" else (cl > o)
    matched = bool(ema_ok and vol_ok and color_ok)
    vol_ratio = round(first_vol / prev_max_vol, 2) if prev_max_vol > 0 else 0.0

    return {
        "matched": matched,
        "side": side,
        "ema_ok": ema_ok,
        "vol_ok": vol_ok,
        "color_ok": color_ok,
        "candle_color": candle_color,
        "first_time": int(first_bar["time"]),
        "first_date": first_dt.strftime("%d %b %H:%M"),
        "first_date_iso": first_dt.date().isoformat(),
        "first_open": round(o, 2),
        "first_high": round(h, 2),
        "first_low": round(l, 2),
        "first_close": round(cl, 2),
        "first_ema9": round(float(ema), 2),
        "first_volume": first_vol,
        "prev_day_date": baseline["prev_day_date"],
        "prev_day_max_volume": prev_max_vol,
        "vol_ratio": vol_ratio,
        "source": "live_919",
    }


def enrich_candles_with_indicators(
    candles: List[Dict],
    candle_type: str = "candles",
    enabled_indicators: Optional[Iterable[str]] = None,
) -> Dict:
    """Compute requested indicators and optional Heikin-Ashi candle transformation."""
    active: Set[str] = set(enabled_indicators) if enabled_indicators is not None else {"ema9", "volume", "rsi14"}
    closes = [float(c["close"]) for c in candles]

    display_candles = compute_heikin_ashi(candles) if candle_type == "heikin_ashi" else candles

    volume_series = []
    if "volume" in active:
        for c in display_candles:
            is_up = float(c["close"]) >= float(c["open"])
            volume_series.append(
                {
                    "time": int(c["time"]),
                    "value": int(c.get("volume", 0)),
                    "color": "#089981" if is_up else "#f23645",
                }
            )

    ema9_pts = _to_line_points(candles, compute_ema(closes, 9)) if "ema9" in active else []
    ema20_pts = _to_line_points(candles, compute_ema(closes, 20)) if "ema20" in active else []
    ema50_pts = _to_line_points(candles, compute_ema(closes, 50)) if "ema50" in active else []
    vwap_pts = _to_line_points(candles, compute_vwap(candles)) if "vwap" in active else []
    rsi_pts = _to_line_points(candles, compute_rsi(closes, 14)) if "rsi14" in active else []
    st_pts, st_dir = compute_supertrend(candles, 10, 3.0) if "supertrend" in active else ([], None)

    if "bb" in active:
        bb = compute_bollinger_bands(closes, 20, 2.0)
        bb_upper = _to_line_points(candles, bb["upper"])
        bb_mid = _to_line_points(candles, bb["middle"])
        bb_lower = _to_line_points(candles, bb["lower"])
    else:
        bb_upper, bb_mid, bb_lower = [], [], []

    def _last_val(pts: List[Dict]) -> Optional[float]:
        for x in reversed(pts):
            if "value" in x:
                return x["value"]
        return None

    latest_st = next((x for x in reversed(st_pts) if "value" in x), None)
    return {
        "candles": display_candles,
        "volume": volume_series,
        "ema9": ema9_pts,
        "ema20": ema20_pts,
        "ema50": ema50_pts,
        "vwap": vwap_pts,
        "supertrend": st_pts,
        "bb_upper": bb_upper,
        "bb_mid": bb_mid,
        "bb_lower": bb_lower,
        "rsi14": rsi_pts,
        "latest": {
            "ema9": _last_val(ema9_pts),
            "ema20": _last_val(ema20_pts),
            "ema50": _last_val(ema50_pts),
            "vwap": _last_val(vwap_pts),
            "supertrend": latest_st["value"] if latest_st else None,
            "supertrend_dir": st_dir,
            "rsi14": _last_val(rsi_pts),
            "volume": int(candles[-1].get("volume", 0)) if candles else 0,
        },
    }
