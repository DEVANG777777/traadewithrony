"""Angel One SmartAPI (SmartConnect + SmartWebSocketV2) live streaming adapter."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Deque, Dict, Iterable, List, Optional, Tuple

import pyotp
import requests
from SmartApi import SmartConnect
from SmartApi.smartWebSocketV2 import SmartWebSocketV2

from app.config import DATA_DIR, INDEX_CONSTITUENTS, INDEX_META, INDEX_ORDER, STOCK_CATALOG, get_settings, has_smartapi_credentials, resolve_index_name
from app.indicators import (
    TIMEFRAME_CONFIG,
    enrich_candles_with_indicators,
    evaluate_915_strategy,
    normalize_candle_type,
    normalize_timeframe,
)

logger = logging.getLogger("smartapi_live")
IST = timezone(timedelta(hours=5, minutes=30))
SCRIP_MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
SCRIP_MASTER_PATH = DATA_DIR / "OpenAPIScripMaster.json"

INDEX_TOKENS = {
    "NIFTY 50": {"exchange": "NSE", "exch_code": SmartWebSocketV2.NSE_CM, "token": "99926000"},
    "BANK NIFTY": {"exchange": "NSE", "exch_code": SmartWebSocketV2.NSE_CM, "token": "99926009"},
    "SENSEX": {"exchange": "BSE", "exch_code": SmartWebSocketV2.BSE_CM, "token": "99919000"},
}


def _is_nse_market_open(now_ist: datetime) -> bool:
    return now_ist.weekday() < 5 and (9, 15) <= (now_ist.hour, now_ist.minute) <= (15, 30)


def _align_ist_bar_ts(ts_sec: float, tf: str) -> int:
    """Align epoch timestamp to exact NSE IST candle buckets (09:15 IST anchor)."""
    tf_norm = normalize_timeframe(tf)
    step_sec = TIMEFRAME_CONFIG[tf_norm]["seconds"]
    dt_ist = datetime.fromtimestamp(float(ts_sec), tz=IST)
    if tf_norm == "1D":
        return int(dt_ist.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    open_ts = int(dt_ist.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
    elapsed = int(ts_sec) - open_ts
    if elapsed >= 0:
        return open_ts + (elapsed // step_sec) * step_sec
    return (int(ts_sec) // step_sec) * step_sec


class SmartAPILiveClient:
    """Connects to Angel One SmartAPI WebSocket 2.0 and maintains 1s-ready live market state."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.connected: bool = False
        self._ws_open: bool = False
        self.status_message: str = "Not connected"
        self.smart_api: Optional[SmartConnect] = None
        self.sws: Optional[SmartWebSocketV2] = None
        self._ws_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        # Token & strike lookup tables
        self.eq_tokens: Dict[str, str] = {}
        self.token_to_eq: Dict[str, str] = {}
        self.nfo_options: Dict[Tuple[str, float, str], Dict] = {}
        self.strikes_by_name: Dict[str, List[float]] = {}
        self.expiry_by_name: Dict[str, str] = {}
        self.lotsize_by_name: Dict[str, int] = {}
        self.token_to_opt: Dict[str, Tuple[str, float, str]] = {}

        # Live tick state
        self.quotes: Dict[str, Dict] = {}
        self.candles_cache: Dict[str, Tuple[float, List[Dict], int]] = {}
        self._candle_fail_ts: Dict[str, float] = {}
        self._enriched_cache: Dict[Tuple, Dict] = {}
        self._strategy_cache: Dict[Tuple[str, str, str], Tuple[float, Dict]] = {}
        self._strategy_targets: List[Tuple[str, str, str, str]] = []
        self._scanner_thread: Optional[threading.Thread] = None
        self._subscribed_tokens: set[str] = set()
        self._seeded_nfo_tokens: set[str] = set()
        self._seeding_in_flight: set[str] = set()
        self._ws_1m_bars: Dict[str, Deque[Dict]] = {}
        self._rest_rate_lock = threading.Lock()
        self._last_rest_ts: float = 0.0
        self._rate_limit_until: float = 0.0
        self._chart_priority_until: float = 0.0
        self._active_symbol: str = "RELIANCE"
        self._active_side: str = "gainer"

    def start(self) -> Tuple[bool, str]:
        """Authenticate with SmartAPI, load scrip master, and start WebSocket V2 thread."""
        if not has_smartapi_credentials():
            self.connected = False
            self.status_message = "SmartAPI credentials not configured"
            return False, self.status_message

        cfg = get_settings()
        try:
            self.stop()
            self._stop_event.clear()

            totp = pyotp.TOTP(cfg["ANGEL_TOTP_SECRET"]).now()
            sc = SmartConnect(api_key=cfg["ANGEL_API_KEY"])
            session = sc.generateSession(cfg["ANGEL_CLIENT_CODE"], cfg["ANGEL_PIN"], totp)
            if not session or not session.get("status"):
                msg = (session or {}).get("message", "SmartAPI login failed")
                self.status_message = msg
                return False, msg

            data = session["data"]
            auth_token = data["jwtToken"]
            feed_token = sc.getfeedToken()
            self.smart_api = sc

            self._load_scrip_master()
            self._seed_initial_market_quotes()

            sws = SmartWebSocketV2(
                auth_token=auth_token,
                api_key=cfg["ANGEL_API_KEY"],
                client_code=cfg["ANGEL_CLIENT_CODE"],
                feed_token=feed_token,
                max_retry_attempt=5,
                retry_strategy=1,
                retry_delay=5,
            )
            sws.on_open = self._on_ws_open
            sws.on_data = self._on_ws_data
            sws.on_error = self._on_ws_error
            sws.on_close = self._on_ws_close
            self.sws = sws

            self._ws_thread = threading.Thread(target=sws.connect, daemon=True, name="SmartAPI-WS")
            self._ws_thread.start()

            self._scanner_thread = threading.Thread(
                target=self._strategy_scanner_loop,
                daemon=True,
                name="Strategy-915-Scanner",
            )
            self._scanner_thread.start()

            self.connected = True
            self.status_message = "Connected to Angel One SmartAPI"
            return True, self.status_message
        except Exception as exc:
            logger.exception("Failed starting SmartAPI client")
            self.connected = False
            self.status_message = f"SmartAPI error: {exc}"
            return False, self.status_message

    def stop(self) -> None:
        self._stop_event.set()
        self._ws_open = False
        if self.sws:
            try:
                self.sws.MAX_RETRY_ATTEMPT = 0
                self.sws.close_connection()
            except Exception:
                pass
        self.sws = None
        self.connected = False
        self._subscribed_tokens.clear()
        self._seeded_nfo_tokens.clear()
        self._seeding_in_flight.clear()
        self._ws_1m_bars.clear()

    def _load_scrip_master(self) -> None:
        """Download and index NSE EQ and nearest-expiry NFO option contracts + strike ladders."""
        refresh = True
        if SCRIP_MASTER_PATH.exists():
            age = time.time() - SCRIP_MASTER_PATH.stat().st_mtime
            if age < 12 * 3600:
                refresh = False

        if refresh:
            resp = requests.get(SCRIP_MASTER_URL, timeout=30)
            resp.raise_for_status()
            SCRIP_MASTER_PATH.write_bytes(resp.content)

        raw = json.loads(SCRIP_MASTER_PATH.read_text(encoding="utf-8"))
        wanted = set(STOCK_CATALOG.keys())
        now_dt = datetime.now(IST).date()

        nfo_candidates: Dict[str, List[Tuple[datetime.date, Dict]]] = {}
        self.eq_tokens.clear()
        self.token_to_eq.clear()

        for row in raw:
            exch = row.get("exch_seg")
            sym = row.get("symbol", "")
            name = row.get("name", "")
            tok = str(row.get("token", ""))
            if exch == "NSE" and sym.endswith("-EQ"):
                base = sym[:-3]
                if base in wanted:
                    self.eq_tokens[base] = tok
                    self.token_to_eq[tok] = base
            elif exch == "NFO" and row.get("instrumenttype") in ("OPTIDX", "OPTSTK"):
                if name == "NIFTY" or name in wanted:
                    exp_str = row.get("expiry", "")
                    try:
                        exp_dt = datetime.strptime(exp_str, "%d%b%Y").date()
                    except ValueError:
                        continue
                    if exp_dt >= now_dt:
                        nfo_candidates.setdefault(name, []).append((exp_dt, row))

        self.nfo_options.clear()
        self.strikes_by_name.clear()
        self.expiry_by_name.clear()
        self.lotsize_by_name.clear()
        self.token_to_opt.clear()
        for name, items in nfo_candidates.items():
            nearest_exp = min(x[0] for x in items)
            self.expiry_by_name[name] = nearest_exp.strftime("%d %b")
            strike_set = set()
            for exp_dt, row in items:
                if exp_dt != nearest_exp:
                    continue
                sym = row.get("symbol", "")
                opt_type = "CE" if sym.endswith("CE") else ("PE" if sym.endswith("PE") else "")
                if not opt_type:
                    continue
                try:
                    strike = round(float(row.get("strike", 0)) / 100.0, 2)
                except ValueError:
                    continue
                if name not in self.lotsize_by_name:
                    try:
                        self.lotsize_by_name[name] = int(row.get("lotsize", 1) or 1)
                    except ValueError:
                        self.lotsize_by_name[name] = 1
                tok = str(row.get("token", ""))
                self.nfo_options[(name, strike, opt_type)] = row
                self.token_to_opt[tok] = (name, strike, opt_type)
                strike_set.add(strike)
            if strike_set:
                self.strikes_by_name[name] = sorted(strike_set)

    def _ingest_market_data_items(self, items: List[Dict]) -> None:
        now = time.time()
        with self._lock:
            for item in items:
                tok = str(item.get("symbolToken", ""))
                ltp = float(item.get("ltp", 0) or 0)
                if ltp <= 0:
                    continue
                close = float(item.get("close", ltp) or ltp)
                net_chg = item.get("netChange")
                pct_raw = item.get("percentChange")
                chg = float(net_chg) if net_chg is not None else (ltp - close)
                pct = float(pct_raw) if pct_raw is not None else (((ltp - close) / close) * 100.0 if close else 0.0)
                self.quotes[tok] = {
                    "ltp": round(ltp, 2),
                    "close": round(close, 2),
                    "change": round(chg, 2),
                    "pct": round(pct, 2),
                    "oi": int(item.get("opnInterest", 0) or 0),
                    "volume": int(item.get("tradeVolume", 0) or 0),
                    "open_day": round(float(item.get("open", 0) or 0), 2),
                    "high_day": round(float(item.get("high", 0) or 0), 2),
                    "low_day": round(float(item.get("low", 0) or 0), 2),
                    "ts": now,
                }

    def _seed_initial_market_quotes(self) -> None:
        """Fetch initial LTP + Close + OI snapshot via REST getMarketData (batches of 50)."""
        if not self.smart_api:
            return
        all_nse = [INDEX_TOKENS["NIFTY 50"]["token"], INDEX_TOKENS["BANK NIFTY"]["token"]] + list(self.eq_tokens.values())
        for i in range(0, len(all_nse), 50):
            batch = all_nse[i:i + 50]
            try:
                res = self.smart_api.getMarketData("FULL", {"NSE": batch})
                self._ingest_market_data_items((res or {}).get("data", {}).get("fetched", []))
            except Exception as exc:
                logger.warning("MarketData NSE batch failed: %s", exc)
            time.sleep(0.15)

        try:
            res = self.smart_api.getMarketData("FULL", {"BSE": [INDEX_TOKENS["SENSEX"]["token"]]})
            self._ingest_market_data_items((res or {}).get("data", {}).get("fetched", []))
        except Exception as exc:
            logger.warning("SENSEX MarketData failed: %s", exc)

    def _get_atm_and_otm_strikes(self, underlying: str, spot_ltp: float) -> Tuple[Optional[float], List[float], List[float]]:
        """Return (atm_strike, [3 OTM CE strikes ascending], [3 OTM PE strikes descending]) from real NFO ladder."""
        strikes = self.strikes_by_name.get(underlying)
        if not strikes or spot_ltp <= 0:
            return None, [], []
        atm_idx = min(range(len(strikes)), key=lambda i: abs(strikes[i] - spot_ltp))
        atm = strikes[atm_idx]
        ce_otm = strikes[atm_idx + 1 : atm_idx + 4]
        pe_otm = [strikes[i] for i in range(atm_idx - 1, max(-1, atm_idx - 4), -1)]
        return atm, ce_otm, pe_otm

    def _seed_nfo_tokens_bg(self, tokens: List[str]) -> None:
        if not self.smart_api or not tokens:
            return
        try:
            for i in range(0, len(tokens), 50):
                batch = tokens[i:i + 50]
                res = self.smart_api.getMarketData("FULL", {"NFO": batch})
                items = (res or {}).get("data", {}).get("fetched", [])
                self._ingest_market_data_items(items)
                with self._lock:
                    self._seeded_nfo_tokens.update(batch)
                time.sleep(0.12)
        except Exception as exc:
            logger.warning("NFO MarketData seed failed: %s", exc)
        finally:
            with self._lock:
                for t in tokens:
                    self._seeding_in_flight.discard(t)

    def _on_ws_open(self, wsapp) -> None:
        logger.info("SmartAPI WebSocket opened")
        self._ws_open = True
        self.connected = True
        self.status_message = "Connected to Angel One SmartAPI"
        self._subscribe_core_streams()

    def _on_ws_error(self, wsapp, error) -> None:
        logger.warning("SmartAPI WebSocket error: %s", error)
        if not self._stop_event.is_set():
            self.status_message = f"WebSocket error: {error}"

    def _on_ws_close(self, wsapp) -> None:
        logger.info("SmartAPI WebSocket closed")
        self._ws_open = False
        if not self._stop_event.is_set():
            self.status_message = "Reconnecting Angel One Live..."

    def _subscribe_core_streams(self) -> None:
        if not self.sws:
            return
        self._subscribed_tokens.clear()
        nse_tokens = [INDEX_TOKENS["NIFTY 50"]["token"], INDEX_TOKENS["BANK NIFTY"]["token"]] + list(self.eq_tokens.values())
        token_groups = [
            {"exchangeType": SmartWebSocketV2.NSE_CM, "tokens": nse_tokens},
            {"exchangeType": SmartWebSocketV2.BSE_CM, "tokens": [INDEX_TOKENS["SENSEX"]["token"]]},
        ]
        try:
            self.sws.subscribe("core_eq", SmartWebSocketV2.QUOTE, token_groups)
            self._subscribed_tokens.update(nse_tokens)
            self._subscribed_tokens.add(INDEX_TOKENS["SENSEX"]["token"])
            self._ensure_option_subscriptions(self._active_symbol)
        except Exception as exc:
            logger.warning("Core WS subscribe failed: %s", exc)

    def _ensure_option_subscriptions(self, symbol: str) -> None:
        nfo_tokens: List[str] = []
        to_seed: List[str] = []

        # Nifty ATM + 3 OTM CE & PE
        nifty_ltp = self.quotes.get(INDEX_TOKENS["NIFTY 50"]["token"], {}).get("ltp", 25600.0)
        n_atm, n_ce, n_pe = self._get_atm_and_otm_strikes("NIFTY", nifty_ltp)
        if n_atm is not None:
            for s in ([n_atm] + n_ce + n_pe):
                for opt_type in ("CE", "PE"):
                    row = self.nfo_options.get(("NIFTY", s, opt_type))
                    if row:
                        tok = str(row["token"])
                        if tok not in self._subscribed_tokens:
                            nfo_tokens.append(tok)
                        if tok not in self._seeded_nfo_tokens and tok not in self._seeding_in_flight:
                            to_seed.append(tok)

        # Active stock ATM + 3 OTM CE & PE
        eq_tok = self.eq_tokens.get(symbol)
        st_ltp = self.quotes.get(eq_tok, {}).get("ltp", 0.0) if eq_tok else 0.0
        s_atm, s_ce, s_pe = self._get_atm_and_otm_strikes(symbol, st_ltp)
        if s_atm is not None:
            for s in ([s_atm] + s_ce + s_pe):
                for opt_type in ("CE", "PE"):
                    row = self.nfo_options.get((symbol, s, opt_type))
                    if row:
                        tok = str(row["token"])
                        if tok not in self._subscribed_tokens:
                            nfo_tokens.append(tok)
                        if tok not in self._seeded_nfo_tokens and tok not in self._seeding_in_flight:
                            to_seed.append(tok)

        if to_seed:
            self._seeding_in_flight.update(to_seed)
            threading.Thread(target=self._seed_nfo_tokens_bg, args=(to_seed,), daemon=True).start()

        if nfo_tokens and self.sws and self._ws_open:
            try:
                self.sws.subscribe("opt_snap", SmartWebSocketV2.SNAP_QUOTE, [
                    {"exchangeType": SmartWebSocketV2.NSE_FO, "tokens": nfo_tokens}
                ])
                self._subscribed_tokens.update(nfo_tokens)
            except Exception as exc:
                logger.warning("Option WS subscribe failed: %s", exc)

    def _on_ws_data(self, wsapp, message: Dict) -> None:
        tok = str(message.get("token", ""))
        if not tok:
            return
        ltp_raw = message.get("last_traded_price", 0)
        close_raw = message.get("closed_price", 0)
        open_day_raw = message.get("open_price_of_the_day", 0)
        high_day_raw = message.get("high_price_of_the_day", 0)
        low_day_raw = message.get("low_price_of_the_day", 0)
        ex_ts_raw = message.get("exchange_timestamp", 0)

        now = time.time()
        tick_ts = now
        if ex_ts_raw:
            try:
                cand_ts = float(ex_ts_raw) / 1000.0
                if abs(now - cand_ts) < 12 * 3600:
                    tick_ts = cand_ts
            except (TypeError, ValueError):
                pass

        with self._lock:
            prev = self.quotes.get(tok, {})
            ltp = round(float(ltp_raw) / 100.0, 2) if ltp_raw else float(prev.get("ltp", 0.0))
            if ltp <= 0:
                return
            close = round(float(close_raw) / 100.0, 2) if close_raw else float(prev.get("close", ltp))
            prev_c = close or ltp or 1.0

            prev_vol = int(prev.get("volume", 0) or 0)
            vol_raw = message.get("volume_trade_for_the_day", None)
            vol = int(vol_raw) if (vol_raw is not None and int(vol_raw or 0) >= prev_vol) else prev_vol

            oi_raw = message.get("open_interest", None)
            oi = int(oi_raw) if oi_raw is not None else int(prev.get("oi", 0) or 0)

            open_d = round(float(open_day_raw) / 100.0, 2) if open_day_raw else float(prev.get("open_day", 0.0))
            high_d = round(float(high_day_raw) / 100.0, 2) if high_day_raw else float(prev.get("high_day", 0.0))
            low_d = round(float(low_day_raw) / 100.0, 2) if low_day_raw else float(prev.get("low_day", 0.0))

            self.quotes[tok] = {
                "ltp": ltp,
                "close": prev_c,
                "change": round(ltp - prev_c, 2),
                "pct": round(((ltp - prev_c) / prev_c) * 100.0, 2),
                "oi": oi,
                "volume": vol,
                "open_day": open_d,
                "high_day": high_d,
                "low_day": low_d,
                "ts": tick_ts,
            }

            if _is_nse_market_open(datetime.fromtimestamp(tick_ts, tz=IST)):
                t1 = _align_ist_bar_ts(tick_ts, "1m")
                bars_q = self._ws_1m_bars.get(tok)
                if bars_q is None:
                    bars_q = deque(maxlen=90)
                    self._ws_1m_bars[tok] = bars_q
                if bars_q and bars_q[-1]["time"] == t1:
                    b = bars_q[-1]
                    b["high"] = max(b["high"], ltp)
                    b["low"] = min(b["low"], ltp)
                    b["close"] = ltp
                    if vol >= b["base_vol"]:
                        b["volume"] = vol - b["base_vol"]
                    b["last_vol"] = vol
                else:
                    base_v = prev_vol if (prev_vol > 0 and vol >= prev_vol) else vol
                    bars_q.append(
                        {
                            "time": t1,
                            "open": ltp,
                            "high": ltp,
                            "low": ltp,
                            "close": ltp,
                            "base_vol": base_v,
                            "last_vol": vol,
                            "volume": max(0, vol - base_v),
                        }
                    )

    def _fetch_candles_rest(self, exchange: str, token: str, tf: str, is_chart: bool = False) -> List[Dict]:
        """Fetch historical 7-day candles from SmartAPI REST with global rate-limit protection."""
        if not self.smart_api or not token:
            return []
        now = time.time()
        if is_chart:
            self._chart_priority_until = now + 2.5
        elif now < self._rate_limit_until or now < self._chart_priority_until:
            return []
        if is_chart and now < self._rate_limit_until:
            return []

        tf_cfg = TIMEFRAME_CONFIG[tf]
        candles: List[Dict] = []
        with self._rest_rate_lock:
            now_locked = time.time()
            if not is_chart and (now_locked < self._rate_limit_until or now_locked < self._chart_priority_until):
                return []
            if is_chart and now_locked < self._rate_limit_until:
                return []
            wait_gap = 0.40 - (now_locked - self._last_rest_ts)
            if wait_gap > 0:
                time.sleep(wait_gap)
            self._last_rest_ts = time.time()

            now_ist = datetime.now(IST)
            try:
                from_ist = (now_ist - timedelta(days=tf_cfg["lookback_days"])).replace(
                    hour=9, minute=15, second=0, microsecond=0
                )
                params = {
                    "exchange": exchange,
                    "symboltoken": token,
                    "interval": tf_cfg["smartapi"],
                    "fromdate": from_ist.strftime("%Y-%m-%d %H:%M"),
                    "todate": now_ist.strftime("%Y-%m-%d %H:%M"),
                }
                res = self.smart_api.getCandleData(params)
                err_code = str((res or {}).get("errorcode", "") or "")
                err_msg = str((res or {}).get("message", "") or "").lower()
                if res and not res.get("status") and (err_code == "AB1021" or "too many" in err_msg or "access rate" in err_msg):
                    self._rate_limit_until = time.time() + 4.0
                    logger.warning("Rate limited on %s:%s:%s (%s), backing off 4s", exchange, token, tf, err_code or err_msg)
                    return []
                rows = (res or {}).get("data") or []
                for r in rows[-2000:]:
                    dt = datetime.fromisoformat(r[0])
                    candles.append(
                        {
                            "time": int(dt.timestamp()),
                            "open": float(r[1]),
                            "high": float(r[2]),
                            "low": float(r[3]),
                            "close": float(r[4]),
                            "volume": int(r[5]),
                        }
                    )
            except Exception as exc:
                msg_str = str(exc).lower()
                if "access rate" in msg_str or "too many" in msg_str or "ab1021" in msg_str:
                    self._rate_limit_until = time.time() + 4.0
                logger.warning("getCandleData failed for %s:%s:%s: %s", exchange, token, tf, exc)
        return candles

    def _strategy_scanner_loop(self) -> None:
        """Background rate-limited scanner evaluating 09:15 9EMA + Vol strategy across Top 10 Gainers & Losers."""
        while not self._stop_event.is_set():
            now = time.time()
            if now < self._chart_priority_until or now < self._rate_limit_until:
                self._stop_event.wait(0.8)
                continue

            with self._lock:
                targets = list(self._strategy_targets)
            now_ist = datetime.now(IST)
            is_open = _is_nse_market_open(now_ist)
            # Once 09:15 bar has closed (after 09:22 IST) or off-market, 9:15 result stays valid longer
            early_open = is_open and (now_ist.hour == 9 and now_ist.minute <= 25)
            strat_ttl = 45.0 if early_open else 300.0

            next_item = None
            with self._lock:
                for item in targets:
                    sym, tok, tf, row_side = item
                    hit = self._strategy_cache.get((sym, tf, row_side))
                    if not hit or (now - hit[0]) >= strat_ttl:
                        next_item = item
                        break

            if not next_item:
                self._stop_event.wait(0.8)
                continue

            sym, tok, tf, row_side = next_item
            cache_key = f"NSE:{tok}:{tf}"
            with self._lock:
                cached = self.candles_cache.get(cache_key)
                candles = list(cached[1]) if (cached and (now - cached[0]) < strat_ttl) else None
                cur_day_vol = int(self.quotes.get(tok, {}).get("volume", 0) or 0)

            if candles is None:
                candles = self._fetch_candles_rest("NSE", tok, tf, is_chart=False)
                if candles:
                    with self._lock:
                        self.candles_cache[cache_key] = (time.time(), candles, cur_day_vol)
                self._stop_event.wait(0.9)

            if candles:
                strat = evaluate_915_strategy(candles, row_side)
                with self._lock:
                    self._strategy_cache[(sym, tf, row_side)] = (time.time(), strat)
            elif time.time() >= self._rate_limit_until and time.time() >= self._chart_priority_until:
                with self._lock:
                    self._strategy_cache[(sym, tf, row_side)] = (time.time(), {"matched": False, "side": row_side})

    def _get_candles(self, exchange: str, token: str, timeframe: str, fallback_ltp: float) -> List[Dict]:
        """Fetch historical 7-day candles without holding _lock and stitch live 1s Angel One WS OHLCV."""
        tf = normalize_timeframe(timeframe)
        cache_key = f"{exchange}:{token}:{tf}"
        now = time.time()
        now_ist = datetime.now(IST)
        is_open = _is_nse_market_open(now_ist)
        ttl = (60.0 if tf in ("1m", "3m") else 120.0) if is_open else 300.0

        need_fetch = False
        candles: List[Dict] = []
        fetch_day_vol = 0
        with self._lock:
            cached = self.candles_cache.get(cache_key)
            quote = dict(self.quotes.get(token, {})) if token else {}
            ws_1m = [dict(b) for b in self._ws_1m_bars.get(token, ())] if token else []
            if cached and (now - cached[0]) < ttl and len(cached[1]) > 1:
                candles = [dict(c) for c in cached[1]]
                fetch_day_vol = int(cached[2]) if len(cached) > 2 else 0
            elif self.smart_api and token:
                last_fail = self._candle_fail_ts.get(cache_key, 0.0)
                if (now - last_fail) >= 5.0 and now >= self._rate_limit_until:
                    need_fetch = True
                elif cached:
                    candles = [dict(c) for c in cached[1]]
                    fetch_day_vol = int(cached[2]) if len(cached) > 2 else 0

        if need_fetch:
            fetched = self._fetch_candles_rest(exchange, token, tf, is_chart=True)
            with self._lock:
                quote = dict(self.quotes.get(token, {})) if token else quote
                ws_1m = [dict(b) for b in self._ws_1m_bars.get(token, ())] if token else ws_1m
                if fetched:
                    fetch_ts = time.time()
                    fetch_day_vol = int(quote.get("volume", 0) or 0)
                    self.candles_cache[cache_key] = (fetch_ts, fetched, fetch_day_vol)
                    self._candle_fail_ts.pop(cache_key, None)
                    candles = [dict(c) for c in fetched]
                else:
                    self._candle_fail_ts[cache_key] = time.time()
                    cached = self.candles_cache.get(cache_key)
                    if cached:
                        candles = [dict(c) for c in cached[1]]
                        fetch_day_vol = int(cached[2]) if len(cached) > 2 else 0

        cur_ltp = float(quote.get("ltp") or fallback_ltp or 0.0)
        if not candles:
            bar_t = _align_ist_bar_ts(now, tf)
            o_val = (float(quote.get("open_day") or 0) if tf == "1D" else 0.0) or cur_ltp
            h_val = (float(quote.get("high_day") or 0) if tf == "1D" else 0.0) or cur_ltp
            l_val = (float(quote.get("low_day") or 0) if tf == "1D" else 0.0) or cur_ltp
            v_val = int(quote.get("volume") or 0) if tf == "1D" else 0
            candles = [{
                "time": bar_t,
                "open": o_val,
                "high": max(o_val, h_val, cur_ltp),
                "low": min(o_val, l_val, cur_ltp) if l_val > 0 else cur_ltp,
                "close": cur_ltp,
                "volume": v_val,
            }]

        if cur_ltp > 0 and is_open:
            if tf == "1D":
                day_t = _align_ist_bar_ts(now, "1D")
                o_d = float(quote.get("open_day") or 0) or cur_ltp
                h_d = max(float(quote.get("high_day") or 0), cur_ltp)
                l_raw = float(quote.get("low_day") or 0)
                l_d = min(l_raw, cur_ltp) if l_raw > 0 else cur_ltp
                v_d = int(quote.get("volume") or 0)
                if candles and candles[-1]["time"] == day_t:
                    last = dict(candles[-1])
                    last["high"] = max(float(last["high"]), h_d)
                    last["low"] = min(float(last["low"]), l_d)
                    last["close"] = cur_ltp
                    last["volume"] = max(int(last.get("volume", 0)), v_d)
                    candles[-1] = last
                elif not candles or day_t > candles[-1]["time"]:
                    candles.append({
                        "time": day_t,
                        "open": o_d,
                        "high": h_d,
                        "low": l_d,
                        "close": cur_ltp,
                        "volume": v_d,
                    })
            else:
                agg: Dict[int, Dict] = {}
                for mb in ws_1m:
                    bt = _align_ist_bar_ts(mb["time"], tf)
                    cur = agg.get(bt)
                    if cur is None:
                        agg[bt] = {
                            "time": bt,
                            "open": float(mb["open"]),
                            "high": float(mb["high"]),
                            "low": float(mb["low"]),
                            "close": float(mb["close"]),
                            "volume": int(mb.get("volume", 0)),
                            "end_day_vol": int(mb.get("last_vol", 0)),
                        }
                    else:
                        cur["high"] = max(cur["high"], float(mb["high"]))
                        cur["low"] = min(cur["low"], float(mb["low"]))
                        cur["close"] = float(mb["close"])
                        cur["volume"] += int(mb.get("volume", 0))
                        cur["end_day_vol"] = max(cur["end_day_vol"], int(mb.get("last_vol", 0)))

                for bt in sorted(agg.keys()):
                    wb = agg[bt]
                    end_dv = wb.pop("end_day_vol", 0)
                    if candles and bt < candles[-1]["time"]:
                        continue
                    if candles and bt == candles[-1]["time"]:
                        last = dict(candles[-1])
                        rest_v = int(last.get("volume", 0))
                        delta_v = max(0, end_dv - fetch_day_vol) if fetch_day_vol > 0 and end_dv >= fetch_day_vol else 0
                        last["high"] = max(float(last["high"]), wb["high"])
                        last["low"] = min(float(last["low"]), wb["low"])
                        last["close"] = wb["close"]
                        last["volume"] = max(rest_v + delta_v, wb["volume"])
                        candles[-1] = last
                    else:
                        candles.append(wb)

                # Ensure latest live tick reflects even before first 1m WS bucket opens if pre-aggregated
                bar_t = _align_ist_bar_ts(now, tf)
                last = dict(candles[-1])
                if last["time"] == bar_t:
                    last["close"] = cur_ltp
                    last["high"] = max(float(last["high"]), cur_ltp)
                    last["low"] = min(float(last["low"]), cur_ltp)
                    candles[-1] = last
                elif bar_t > last["time"]:
                    candles.append({
                        "time": bar_t,
                        "open": cur_ltp,
                        "high": cur_ltp,
                        "low": cur_ltp,
                        "close": cur_ltp,
                        "volume": 0,
                    })
        return candles

    def _enrich_cached(
        self,
        token: str,
        candles: List[Dict],
        candle_type: str,
        indicators: Iterable[str],
    ) -> Dict:
        """Cache enriched candle+indicator payload unless trailing bar or settings changed."""
        inds_key = tuple(sorted(set(indicators)))
        last = candles[-1] if candles else {}
        sig = (
            len(candles),
            last.get("time"),
            last.get("open"),
            last.get("high"),
            last.get("low"),
            last.get("close"),
            last.get("volume"),
        )
        cache_key = (token, candle_type, inds_key)
        hit = self._enriched_cache.get(cache_key)
        if hit and hit[0] == sig:
            return hit[1]
        enriched = enrich_candles_with_indicators(candles, candle_type=candle_type, enabled_indicators=inds_key)
        if len(self._enriched_cache) > 120:
            self._enriched_cache.clear()
        self._enriched_cache[cache_key] = (sig, enriched)
        return enriched

    def _build_4col_option_chain(self, symbol: str, spot_ltp: float, active_opt_type: str = "CE") -> Dict:
        """Build 4-column Option Chain (OTM 3 CE..ATM..OTM 3 PE) with 3-OTM Price & OI sums."""
        atm, ce_otm_strikes, pe_otm_strikes = self._get_atm_and_otm_strikes(symbol, spot_ltp)
        lot_size = self.lotsize_by_name.get(symbol, 1)
        expiry = self.expiry_by_name.get(symbol, "--")
        rows = []
        ce_otm_oi_sum = 0
        pe_otm_oi_sum = 0
        ce_otm_price_sum = 0.0
        pe_otm_price_sum = 0.0

        if atm is not None:
            for i, s in enumerate(reversed(ce_otm_strikes)):
                label = f"OTM {len(ce_otm_strikes) - i} CE"
                r = self.nfo_options.get((symbol, s, "CE"), {})
                q = self.quotes.get(str(r.get("token", "")), {"ltp": 0.0, "oi": 0})
                ce_otm_oi_sum += q["oi"]
                ce_otm_price_sum += float(q["ltp"])
                rows.append({"type": label, "kind": "CE", "strike": s, "ltp": q["ltp"], "oi": q["oi"]})

            r_atm = self.nfo_options.get((symbol, atm, active_opt_type), {})
            q_atm = self.quotes.get(str(r_atm.get("token", "")), {"ltp": 0.0, "oi": 0})
            rows.append({"type": "ATM", "kind": "ATM", "strike": atm, "ltp": q_atm["ltp"], "oi": q_atm["oi"]})

            for i, s in enumerate(pe_otm_strikes):
                label = f"OTM {i + 1} PE"
                r = self.nfo_options.get((symbol, s, "PE"), {})
                q = self.quotes.get(str(r.get("token", "")), {"ltp": 0.0, "oi": 0})
                pe_otm_oi_sum += q["oi"]
                pe_otm_price_sum += float(q["ltp"])
                rows.append({"type": label, "kind": "PE", "strike": s, "ltp": q["ltp"], "oi": q["oi"]})

        return {
            "symbol": symbol,
            "expiry": expiry,
            "lot_size": lot_size,
            "atm_strike": atm if atm is not None else 0,
            "rows": rows,
            "call_otm3_oi_sum": ce_otm_oi_sum,
            "put_otm3_oi_sum": pe_otm_oi_sum,
            "call_otm3_price_sum": round(ce_otm_price_sum, 2),
            "put_otm3_price_sum": round(pe_otm_price_sum, 2),
        }

    def _attach_strategy_flags(self, items: List[Dict], row_side: str, tf: str) -> List[Dict]:
        """Evaluate cached candles if present and attach star + 9:15 strategy metadata."""
        now = time.time()
        out = []
        for idx_rank, x in enumerate(items, 1):
            sym = x["symbol"]
            strat_hit = self._strategy_cache.get((sym, tf, row_side))
            strat = strat_hit[1] if strat_hit else None
            if strat is None:
                tok = self.eq_tokens.get(sym, "")
                cached = self.candles_cache.get(f"NSE:{tok}:{tf}")
                if cached and cached[1]:
                    strat = evaluate_915_strategy(cached[1], row_side)
                    self._strategy_cache[(sym, tf, row_side)] = (now, strat)
                else:
                    strat = {"matched": False, "side": row_side, "pending": True}
            out.append({"rank": idx_rank, **x, "star": bool(strat.get("matched")), "strategy": strat})
        return out

    def get_snapshot(
        self,
        index_name: str = "Nifty 50",
        symbol: str = "BEL",
        side: str = "gainer",
        spot_tf: str = "5m",
        opt_tf: str = "5m",
        spot_candle_type: str = "candles",
        opt_candle_type: str = "candles",
        spot_indicators: Optional[Iterable[str]] = None,
        opt_indicators: Optional[Iterable[str]] = None,
    ) -> Dict:
        with self._lock:
            self._active_symbol = symbol
            self._active_side = side

            idx = resolve_index_name(index_name)
            pool_items = []
            for sym in INDEX_CONSTITUENTS[idx]:
                tok = self.eq_tokens.get(sym)
                if not tok or tok not in self.quotes:
                    continue
                q = self.quotes[tok]
                pool_items.append({"symbol": sym, "ltp": q["ltp"], "pct": q["pct"], "change": q["change"]})

            gainers = sorted(pool_items, key=lambda x: x["pct"], reverse=True)[:10]
            losers = sorted(pool_items, key=lambda x: x["pct"])[:10]

            side_norm = "loser" if side == "loser" else "gainer"
            active_list = losers if side_norm == "loser" else gainers
            if symbol not in self.eq_tokens and active_list:
                symbol = active_list[0]["symbol"]

            self._ensure_option_subscriptions(symbol)

            s_tf = normalize_timeframe(spot_tf)
            o_tf = normalize_timeframe(opt_tf)
            s_ct = normalize_candle_type(spot_candle_type)
            o_ct = normalize_candle_type(opt_candle_type)

            eq_tok = self.eq_tokens.get(symbol, "")
            eq_q = dict(self.quotes.get(eq_tok, {"ltp": 0.0, "change": 0.0, "pct": 0.0}))
            atm, _, _ = self._get_atm_and_otm_strikes(symbol, eq_q["ltp"])
            opt_type = "PE" if side_norm == "loser" else "CE"
            atm_opt_row = self.nfo_options.get((symbol, atm, opt_type), {}) if atm is not None else {}
            atm_opt_tok = str(atm_opt_row.get("token", ""))
            atm_opt_q = dict(self.quotes.get(atm_opt_tok, {"ltp": 0.0, "pct": 0.0}))

        # Fetch missing REST history WITHOUT holding self._lock so live WS ticks keep updating every millisecond
        spot_candles = self._get_candles("NSE", eq_tok, s_tf, eq_q["ltp"])
        atm_opt_candles = self._get_candles("NFO", atm_opt_tok, o_tf, atm_opt_q["ltp"]) if atm_opt_tok else spot_candles

        with self._lock:
            eq_q = dict(self.quotes.get(eq_tok, eq_q))
            atm_opt_q = dict(self.quotes.get(atm_opt_tok, atm_opt_q)) if atm_opt_tok else atm_opt_q
            spot_inds = spot_indicators if spot_indicators is not None else ["ema9", "volume", "rsi14"]
            spot_enriched = self._enrich_cached(f"NSE:{eq_tok}:{s_tf}", spot_candles, s_ct, spot_inds)
            active_strategy = evaluate_915_strategy(spot_candles, side_norm)
            self._strategy_cache[(symbol, s_tf, side_norm)] = (time.time(), active_strategy)

            # Queue background 9:15 scanner prioritizing the currently viewed side
            ordered_scan = (
                [(x["symbol"], self.eq_tokens.get(x["symbol"], ""), s_tf, side_norm) for x in active_list]
                + [
                    (x["symbol"], self.eq_tokens.get(x["symbol"], ""), s_tf, "gainer" if side_norm == "loser" else "loser")
                    for x in (gainers if side_norm == "loser" else losers)
                ]
            )
            self._strategy_targets = [t for t in ordered_scan if t[1]]

            gainer_rows = self._attach_strategy_flags(gainers, "gainer", s_tf)
            loser_rows = self._attach_strategy_flags(losers, "loser", s_tf)

            opt_inds = opt_indicators if opt_indicators is not None else ["volume"]
            atm_opt_enriched = self._enrich_cached(
                f"NFO:{atm_opt_tok or eq_tok}:{o_tf}",
                atm_opt_candles,
                o_ct,
                opt_inds,
            )

            # Both Option Chains in identical 4-col format (Type, Strike, LTP, OI + 3-OTM Sums)
            stock_oc = self._build_4col_option_chain(symbol, eq_q["ltp"], active_opt_type=opt_type)
            nifty_tok = INDEX_TOKENS["NIFTY 50"]["token"]
            nifty_q = self.quotes.get(nifty_tok, {"ltp": 0.0, "change": 0.0, "pct": 0.0})
            nifty_oc = self._build_4col_option_chain("NIFTY", nifty_q["ltp"], active_opt_type="CE")

            idx_hdr = []
            for name in ("NIFTY 50", "BANK NIFTY", "SENSEX"):
                q = self.quotes.get(INDEX_TOKENS[name]["token"], {"ltp": 0.0, "change": 0.0, "pct": 0.0})
                idx_hdr.append({"symbol": name, "ltp": q["ltp"], "change": q["change"], "pct": q["pct"]})

            atm_display = atm if atm is not None else 0
            contract_label = (
                f"{symbol} {int(atm_display) if atm_display == int(atm_display) else atm_display:,} {opt_type}"
                if atm_opt_tok else f"{symbol} (No NFO Option)"
            )
            return {
                "timestamp": int(time.time()),
                "mode": "live",
                "mode_label": "ANGEL ONE SMARTAPI LIVE",
                "indices_header": idx_hdr,
                "available_indices": INDEX_ORDER,
                "available_indices_meta": INDEX_META,
                "selected_index": idx,
                "selected_side": side_norm,
                "selected_symbol": symbol,
                "gainers": gainer_rows,
                "losers": loser_rows,
                "stock_spot": {
                    "symbol": symbol,
                    "ltp": eq_q["ltp"],
                    "change": eq_q["change"],
                    "pct": eq_q["pct"],
                    "timeframe": s_tf,
                    "candle_type": s_ct,
                    "chart": spot_enriched,
                    "strategy": active_strategy,
                },
                "stock_atm_option": {
                    "symbol": symbol,
                    "contract_name": contract_label,
                    "option_type": opt_type,
                    "rule_side": side_norm,
                    "strike": atm_display,
                    "ltp": atm_opt_q["ltp"],
                    "pct": atm_opt_q["pct"],
                    "timeframe": o_tf,
                    "candle_type": o_ct,
                    "chart": atm_opt_enriched,
                },
                "stock_option_chain": stock_oc,
                "nifty_option_chain": nifty_oc,
            }
