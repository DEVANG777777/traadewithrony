"""Angel One SmartAPI (SmartConnect + SmartWebSocketV2) live streaming adapter."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Deque, Dict, Iterable, List, Optional, Tuple

import pyotp
import requests
from SmartApi import SmartConnect
from SmartApi.smartWebSocketV2 import SmartWebSocketV2
try:
    from logzero import logger as _smartapi_logzero_logger
except Exception:
    _smartapi_logzero_logger = None

from app.config import (
    DATA_DIR,
    FNO_SYMBOL_SET,
    INDEX_CONSTITUENTS,
    INDEX_META,
    INDEX_ORDER,
    STOCK_CATALOG,
    get_settings,
    has_smartapi_credentials,
    resolve_index_name,
)
from app.indicators import (
    TIMEFRAME_CONFIG,
    enrich_candles_with_indicators,
    evaluate_915_from_live_bar,
    evaluate_915_strategy,
    extract_prev_day_baseline,
    normalize_candle_type,
    normalize_timeframe,
)
from app.nifty_signals import collect_candidate_pairs, evaluate_nifty_ema9_oi_signals

logger = logging.getLogger("smartapi_live")
IST = timezone(timedelta(hours=5, minutes=30))

_SECRET_PATTERNS = [
    (re.compile(r"Headers:\s*\{[^}]*\}", re.I), "Headers: {[REDACTED]}"),
    (re.compile(r"Bearer\s+[A-Za-z0-9\-_\.]+", re.I), "Bearer [REDACTED]"),
    (
        re.compile(
            r"((?:x-privatekey|api[-_]?key|authorization|jwt[-_]?token|feed[-_]?token|"
            r"refresh[-_]?token|password|pin|totp|x-clientlocalip|x-clientpublicip|"
            r"x-macaddress)['\"]?\s*[:=]\s*['\"]?)([^'\",\}\]\s]+)",
            re.I,
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"eyJ[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+"), "[JWT_REDACTED]"),
]


def _redact_secrets(text: str) -> str:
    if not text:
        return ""
    out = str(text)
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


class _SecretRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            redacted = _redact_secrets(msg)
            if redacted != msg:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True


_REDACT_FILTER = _SecretRedactingFilter()


def _install_log_redaction() -> None:
    targets: List[Optional[logging.Logger]] = [logger, _smartapi_logzero_logger]
    for mod_name in ("SmartApi.smartConnect", "SmartApi.smartWebSocketV2"):
        targets.append(logging.getLogger(mod_name))
    for log_obj in targets:
        if log_obj is None:
            continue
        if _REDACT_FILTER not in log_obj.filters:
            log_obj.addFilter(_REDACT_FILTER)
        for h in list(getattr(log_obj, "handlers", ())):
            if _REDACT_FILTER not in h.filters:
                h.addFilter(_REDACT_FILTER)


def _is_token_error(res: Optional[Dict] = None, exc: Optional[BaseException] = None) -> bool:
    if res and not res.get("status"):
        err_code = str(res.get("errorcode", "") or "").upper()
        err_msg = str(res.get("message", "") or "").lower()
        if err_code in ("AG8001", "AB1010", "AG8002") or "invalid token" in err_msg or "token expired" in err_msg:
            return True
    if exc is not None:
        exc_msg = str(exc).lower()
        if "invalid token" in exc_msg or "token expired" in exc_msg or "ag8001" in exc_msg or "tokenexception" in exc_msg:
            return True
    return False


_install_log_redaction()
SCRIP_MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
SCRIP_MASTER_PATH = DATA_DIR / "OpenAPIScripMaster.json"
SCRIP_FILTERED_PATH = DATA_DIR / "scrip_filtered.json"
BASELINE_CACHE_PATH = DATA_DIR / "prev_day_baseline.json"
STRATEGY_CACHE_PATH = DATA_DIR / "strategy_915_cache.json"
NIFTY_OI_CACHE_PATH = DATA_DIR / "nifty_oi_cache.json"

INDEX_TOKENS = {
    "NIFTY 50": {"exchange": "NSE", "exch_code": SmartWebSocketV2.NSE_CM, "token": "99926000"},
    "BANK NIFTY": {"exchange": "NSE", "exch_code": SmartWebSocketV2.NSE_CM, "token": "99926009"},
    "SENSEX": {"exchange": "BSE", "exch_code": SmartWebSocketV2.BSE_CM, "token": "99919000"},
}


from app.holidays import is_nse_holiday, is_nse_market_open, is_nse_trading_day


def _is_nse_market_open(now_ist: datetime) -> bool:
    return is_nse_market_open(now_ist)


def _strategy_window_state(now_ist: datetime) -> str:
    """Return 09:15 strategy phase: waiting_919 | live_919 | post_920 | off_market."""
    if is_nse_trading_day(now_ist):
        t = (now_ist.hour, now_ist.minute, now_ist.second)
        if (9, 0, 0) <= t < (9, 19, 0):
            return "waiting_919"
        if (9, 19, 0) <= t < (9, 20, 5):
            return "live_919"
        if (9, 20, 5) <= t <= (15, 30, 0):
            return "post_920"
    return "off_market"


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
        self.nifty_fut_token: str = ""
        self.nifty_fut_symbol: str = ""
        self.nifty_fut_lotsize: int = 65
        self._nifty_opt_oi_hist: Dict[Tuple[str, int, str], Dict[int, float]] = {}
        self._nifty_opt_oi_fetched_ts: Dict[Tuple[str, int, str], float] = {}
        self._nifty_oi_targets: List[Tuple[int, str]] = []
        self._live_nifty_otm3_oi: Dict[int, Tuple[float, float]] = {}
        self._nifty_oi_thread: Optional[threading.Thread] = None
        self._nifty_sig_cache: Dict[str, Tuple[Tuple, Dict]] = {}
        self._bot_nifty_sig: Optional[Dict] = None
        self._bot_nifty_5m_sig: Optional[Dict] = None
        self._bot_nifty_pdh_sig: Optional[Dict] = None
        self._load_nifty_oi_cache()

        # Live tick state
        self.quotes: Dict[str, Dict] = {}
        self.candles_cache: Dict[str, Tuple[float, List[Dict], int]] = {}
        self._candle_fail_ts: Dict[str, float] = {}
        self._enriched_cache: Dict[Tuple, Dict] = {}
        self._strategy_cache: Dict[Tuple[str, str, str], Tuple[float, Dict]] = {}
        self._strategy_targets: List[Tuple[str, str, str, str]] = []
        self._option_prefetch_targets: List[Tuple[str, str, str]] = []
        self._priority_candle_queue: Deque[Tuple[str, str, str]] = deque(maxlen=10)
        self._priority_candle_inflight: set[str] = set()
        self._priority_candle_event = threading.Event()
        self._priority_candle_thread: Optional[threading.Thread] = None
        self._scanner_thread: Optional[threading.Thread] = None
        self._subscribed_tokens: set[str] = set()
        self._seeded_nfo_tokens: set[str] = set()
        self._seeding_in_flight: set[str] = set()
        self._ws_1m_bars: Dict[str, Deque[Dict]] = {}
        self._rest_rate_lock = threading.Lock()
        self._relogin_lock = threading.Lock()
        self._last_relogin_ts: float = 0.0
        self._last_rest_ts: float = 0.0
        self._rate_limit_until: float = 0.0
        self._chart_priority_until: float = 0.0
        self._last_t2_view_ts: float = 0.0
        self._last_ws_data_ts: float = 0.0
        self._pinned_opt_contracts: set[str] = set()
        self._scrip_loaded_date: str = ""
        self._scrip_refresh_attempt_ts: float = 0.0
        self._active_symbol: str = "RELIANCE"
        self._active_side: str = "gainer"
        self._prev_day_baselines: Dict[str, Dict] = {}
        self._baseline_date_iso: str = ""
        self._baseline_dirty_count: int = 0
        self._last_919_quote_refresh_day: str = ""
        self._last_919_mid_refresh_day: str = ""
        self._strategy_dirty_count: int = 0
        self._load_prev_day_baselines()
        self._load_strategy_cache()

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
            _install_log_redaction()
            session = sc.generateSession(cfg["ANGEL_CLIENT_CODE"], cfg["ANGEL_PIN"], totp)
            if not session or not session.get("status"):
                msg = _redact_secrets((session or {}).get("message", "SmartAPI login failed"))
                self.status_message = msg
                return False, msg

            sc.session_expiry_hook = lambda: self._try_relogin("session_expiry_hook")
            data = session["data"]
            auth_token = data["jwtToken"]
            feed_token = sc.getfeedToken()
            self.smart_api = sc

            self._load_prev_day_baselines()
            self._load_strategy_cache()
            self._load_scrip_master()
            self._seed_initial_market_quotes()
            self._seed_default_strategy_targets()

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
            _install_log_redaction()

            self._scanner_thread = threading.Thread(
                target=self._strategy_scanner_loop,
                daemon=True,
                name="Strategy-915-Scanner",
            )
            self._scanner_thread.start()

            self._nifty_oi_thread = threading.Thread(
                target=self._nifty_oi_loader_loop,
                daemon=True,
                name="Nifty-OI-History",
            )
            self._nifty_oi_thread.start()

            self._priority_candle_thread = threading.Thread(
                target=self._priority_candle_worker,
                daemon=True,
                name="Priority-Candle-Fetch",
            )
            self._priority_candle_thread.start()

            self.connected = True
            self.status_message = "Connected to Angel One SmartAPI"
            return True, self.status_message
        except Exception as exc:
            logger.exception("Failed starting SmartAPI client")
            self.connected = False
            self.status_message = f"SmartAPI error: {_redact_secrets(str(exc))}"
            return False, self.status_message

    def _try_relogin(self, reason: str) -> bool:
        """Refresh SmartAPI session/WebSocket on Invalid Token with a 60s cooldown."""
        if self._stop_event.is_set() or not has_smartapi_credentials():
            return False
        if not self._relogin_lock.acquire(blocking=False):
            return False
        try:
            now = time.time()
            if now - self._last_relogin_ts < 60.0:
                return False
            self._last_relogin_ts = now
            cfg = get_settings()
            logger.warning("SmartAPI token refresh triggered (%s)", _redact_secrets(reason))
            totp = pyotp.TOTP(cfg["ANGEL_TOTP_SECRET"]).now()
            sc = SmartConnect(api_key=cfg["ANGEL_API_KEY"])
            _install_log_redaction()
            session = sc.generateSession(cfg["ANGEL_CLIENT_CODE"], cfg["ANGEL_PIN"], totp)
            if not session or not session.get("status"):
                msg = _redact_secrets((session or {}).get("message", "SmartAPI relogin failed"))
                logger.warning("SmartAPI relogin failed: %s", msg)
                self.status_message = msg
                return False
            sc.session_expiry_hook = lambda: self._try_relogin("session_expiry_hook")
            data = session["data"]
            auth_token = data["jwtToken"]
            feed_token = sc.getfeedToken()
            self.smart_api = sc
            self._rate_limit_until = 0.0
            self._candle_fail_ts.clear()

            old_sws = self.sws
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
            if old_sws:
                try:
                    old_sws.MAX_RETRY_ATTEMPT = 0
                    old_sws.close_connection()
                except Exception:
                    pass
            self._ws_thread = threading.Thread(target=sws.connect, daemon=True, name="SmartAPI-WS")
            self._ws_thread.start()
            _install_log_redaction()
            self.connected = True
            self.status_message = "Connected to Angel One SmartAPI"
            logger.info("SmartAPI session refreshed successfully")
            return True
        except Exception as exc:
            logger.warning("SmartAPI relogin error: %s", _redact_secrets(str(exc)))
            return False
        finally:
            self._relogin_lock.release()

    def stop(self) -> None:
        self._stop_event.set()
        self._priority_candle_event.set()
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

    def _apply_scrip_indexes(
        self,
        eq_tokens: Dict[str, str],
        nfo_options: Dict[Tuple[str, float, str], Dict],
        strikes_by_name: Dict[str, List[float]],
        expiry_by_name: Dict[str, str],
        lotsize_by_name: Dict[str, int],
        nifty_fut: Dict,
    ) -> None:
        with self._lock:
            self.eq_tokens = eq_tokens
            self.token_to_eq = {tok: sym for sym, tok in eq_tokens.items()}
            self.nfo_options = nfo_options
            self.strikes_by_name = strikes_by_name
            self.expiry_by_name = expiry_by_name
            self.lotsize_by_name = lotsize_by_name
            self.token_to_opt = {
                str(row.get("token", "")): key
                for key, row in nfo_options.items()
                if row.get("token")
            }
            self.nifty_fut_token = str(nifty_fut.get("token", "") or "")
            self.nifty_fut_symbol = str(nifty_fut.get("symbol", "") or "")
            self.nifty_fut_lotsize = max(1, int(nifty_fut.get("lotsize", 65) or 65))

    def _save_filtered_scrip_cache(
        self,
        date_iso: str,
        eq_tokens: Dict[str, str],
        nfo_options: Dict[Tuple[str, float, str], Dict],
        strikes_by_name: Dict[str, List[float]],
        expiry_by_name: Dict[str, str],
        lotsize_by_name: Dict[str, int],
        nifty_fut: Dict,
    ) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            compact_opts = [
                [name, strike, opt_type, {"token": str(row.get("token", "")), "symbol": row.get("symbol", ""), "lotsize": row.get("lotsize", 1)}]
                for (name, strike, opt_type), row in nfo_options.items()
            ]
            payload = {
                "date": date_iso,
                "eq_tokens": eq_tokens,
                "strikes_by_name": strikes_by_name,
                "expiry_by_name": expiry_by_name,
                "lotsize_by_name": lotsize_by_name,
                "nifty_fut": nifty_fut,
                "nfo_options": compact_opts,
            }
            tmp_path = SCRIP_FILTERED_PATH.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
            tmp_path.replace(SCRIP_FILTERED_PATH)
        except Exception as exc:
            logger.warning("Failed saving compact scrip cache: %s", exc)

    def _load_filtered_scrip_cache(self, today_iso: str) -> bool:
        if not SCRIP_FILTERED_PATH.exists():
            return False
        try:
            payload = json.loads(SCRIP_FILTERED_PATH.read_text(encoding="utf-8"))
            if payload.get("date") != today_iso:
                return False
            eq_tokens = {str(k): str(v) for k, v in (payload.get("eq_tokens") or {}).items()}
            if not eq_tokens:
                return False
            nfo_options = {
                (str(item[0]), float(item[1]), str(item[2])): item[3]
                for item in (payload.get("nfo_options") or [])
            }
            strikes_by_name = {
                str(k): [float(x) for x in v]
                for k, v in (payload.get("strikes_by_name") or {}).items()
            }
            expiry_by_name = {str(k): str(v) for k, v in (payload.get("expiry_by_name") or {}).items()}
            lotsize_by_name = {str(k): int(v) for k, v in (payload.get("lotsize_by_name") or {}).items()}
            nifty_fut = payload.get("nifty_fut") or {}
            self._apply_scrip_indexes(eq_tokens, nfo_options, strikes_by_name, expiry_by_name, lotsize_by_name, nifty_fut)
            logger.info("Loaded compact scrip cache (%d EQ, %d NFO opts)", len(eq_tokens), len(nfo_options))
            return True
        except Exception as exc:
            logger.warning("Compact scrip cache load failed: %s", exc)
            return False

    def _parse_raw_scrip_master(self) -> None:
        raw = json.loads(SCRIP_MASTER_PATH.read_text(encoding="utf-8"))
        wanted = set(STOCK_CATALOG.keys())
        now_dt = datetime.now(IST).date()

        nfo_candidates: Dict[str, List[Tuple[datetime.date, Dict]]] = {}
        nifty_fut_candidates: List[Tuple[datetime.date, Dict]] = []
        eq_tokens: Dict[str, str] = {}

        for row in raw:
            exch = row.get("exch_seg")
            sym = row.get("symbol", "")
            name = row.get("name", "")
            tok = str(row.get("token", ""))
            if exch == "NSE" and sym.endswith("-EQ"):
                base = sym[:-3]
                if base in wanted:
                    eq_tokens[base] = tok
            elif exch == "NSE" and sym.endswith(("-BE", "-RR")):
                base = sym.rsplit("-", 1)[0]
                if base in wanted and base not in eq_tokens:
                    eq_tokens[base] = tok
            elif exch == "NFO" and row.get("instrumenttype") in ("OPTIDX", "OPTSTK"):
                if name == "NIFTY" or name in FNO_SYMBOL_SET:
                    exp_str = row.get("expiry", "")
                    try:
                        exp_dt = datetime.strptime(exp_str, "%d%b%Y").date()
                    except ValueError:
                        continue
                    if exp_dt >= now_dt:
                        nfo_candidates.setdefault(name, []).append((exp_dt, row))
            elif exch == "NFO" and row.get("instrumenttype") == "FUTIDX" and name == "NIFTY":
                exp_str = row.get("expiry", "")
                try:
                    exp_dt = datetime.strptime(exp_str, "%d%b%Y").date()
                except ValueError:
                    continue
                if exp_dt >= now_dt:
                    nifty_fut_candidates.append((exp_dt, row))

        nifty_fut = {"token": "", "symbol": "", "lotsize": 65}
        if nifty_fut_candidates:
            nearest_fut_dt, nearest_fut_row = min(nifty_fut_candidates, key=lambda x: x[0])
            try:
                fut_lot = max(1, int(nearest_fut_row.get("lotsize", 65) or 65))
            except (TypeError, ValueError):
                fut_lot = 65
            nifty_fut = {
                "token": str(nearest_fut_row.get("token", "")),
                "symbol": str(nearest_fut_row.get("symbol", "")),
                "lotsize": fut_lot,
            }
            logger.info(
                "Selected NIFTY Futures for index volume: %s (token=%s, exp=%s, lotsize=%d)",
                nifty_fut["symbol"], nifty_fut["token"], nearest_fut_dt, fut_lot,
            )

        nfo_options: Dict[Tuple[str, float, str], Dict] = {}
        strikes_by_name: Dict[str, List[float]] = {}
        expiry_by_name: Dict[str, str] = {}
        lotsize_by_name: Dict[str, int] = {}
        for name, items in nfo_candidates.items():
            nearest_exp = min(x[0] for x in items)
            expiry_by_name[name] = nearest_exp.strftime("%d %b")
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
                if name not in lotsize_by_name:
                    try:
                        lotsize_by_name[name] = int(row.get("lotsize", 1) or 1)
                    except ValueError:
                        lotsize_by_name[name] = 1
                nfo_options[(name, strike, opt_type)] = {
                    "token": str(row.get("token", "")),
                    "symbol": sym,
                    "lotsize": lotsize_by_name[name],
                }
                strike_set.add(strike)
            if strike_set:
                strikes_by_name[name] = sorted(strike_set)

        self._apply_scrip_indexes(eq_tokens, nfo_options, strikes_by_name, expiry_by_name, lotsize_by_name, nifty_fut)
        self._save_filtered_scrip_cache(
            now_dt.isoformat(), eq_tokens, nfo_options, strikes_by_name, expiry_by_name, lotsize_by_name, nifty_fut
        )

    def _refresh_scrip_master_bg(self) -> None:
        try:
            resp = requests.get(SCRIP_MASTER_URL, timeout=(10, 45))
            resp.raise_for_status()
            tmp_path = SCRIP_MASTER_PATH.with_suffix(".tmp")
            tmp_path.write_bytes(resp.content)
            tmp_path.replace(SCRIP_MASTER_PATH)
            self._parse_raw_scrip_master()
            self._scrip_loaded_date = datetime.now(IST).date().isoformat()
            logger.info("Background scrip master refresh complete (%d bytes)", len(resp.content))
        except Exception as exc:
            logger.warning("Background scrip master refresh failed: %s", exc)

    def _load_scrip_master(self) -> None:
        """Load compact scrip cache immediately (~0.1s) and refresh 40MB master in background when stale."""
        today_iso = datetime.now(IST).date().isoformat()
        raw_exists = SCRIP_MASTER_PATH.exists()
        raw_stale = (not raw_exists) or ((time.time() - SCRIP_MASTER_PATH.stat().st_mtime) >= 12 * 3600)

        if self._load_filtered_scrip_cache(today_iso):
            self._scrip_loaded_date = today_iso
            if raw_stale:
                threading.Thread(target=self._refresh_scrip_master_bg, daemon=True, name="ScripMaster-Refresh").start()
            return

        if raw_exists:
            self._parse_raw_scrip_master()
            self._scrip_loaded_date = today_iso
            if raw_stale:
                threading.Thread(target=self._refresh_scrip_master_bg, daemon=True, name="ScripMaster-Refresh").start()
            return

        resp = requests.get(SCRIP_MASTER_URL, timeout=(10, 45))
        resp.raise_for_status()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        SCRIP_MASTER_PATH.write_bytes(resp.content)
        self._parse_raw_scrip_master()
        self._scrip_loaded_date = today_iso

    def _ingest_market_data_items(self, items: List[Dict]) -> None:
        now = time.time()
        with self._lock:
            for item in items:
                tok = str(item.get("symbolToken", ""))
                ltp = float(item.get("ltp", 0) or 0)
                oi_val = int(item.get("opnInterest", 0) or 0)
                if ltp <= 0 and oi_val <= 0:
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
                    "oi": oi_val,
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

        if self.nifty_fut_token:
            try:
                res = self.smart_api.getMarketData("FULL", {"NFO": [self.nifty_fut_token]})
                self._ingest_market_data_items((res or {}).get("data", {}).get("fetched", []))
            except Exception as exc:
                logger.warning("NIFTY Futures MarketData seed failed: %s", exc)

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
        safe_err = _redact_secrets(str(error))
        logger.warning("SmartAPI WebSocket error: %s", safe_err)
        if not self._stop_event.is_set():
            self.status_message = f"WebSocket error: {safe_err}"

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
        if self.nifty_fut_token:
            token_groups.append({"exchangeType": SmartWebSocketV2.NSE_FO, "tokens": [self.nifty_fut_token]})
        try:
            self.sws.subscribe("core_eq", SmartWebSocketV2.QUOTE, token_groups)
            self._subscribed_tokens.update(nse_tokens)
            self._subscribed_tokens.add(INDEX_TOKENS["SENSEX"]["token"])
            if self.nifty_fut_token:
                self._subscribed_tokens.add(self.nifty_fut_token)
            self._ensure_option_subscriptions(self._active_symbol)
        except Exception as exc:
            logger.warning("Core WS subscribe failed: %s", exc)

    def set_pinned_option_contracts(self, names: Iterable[str]) -> None:
        """Keep open paper-position option strikes subscribed across WS reconnects and restarts."""
        cleaned = {str(n).strip().upper() for n in (names or []) if str(n).strip()}
        with self._lock:
            self._pinned_opt_contracts = cleaned

    def _format_opt_contract_name(self, name: str, strike: float, opt_type: str) -> str:
        strike_lbl = int(strike) if float(strike).is_integer() else strike
        exp_tag = str(self.expiry_by_name.get(name, "") or "").strip().upper()
        if exp_tag:
            return f"{name} {exp_tag} {strike_lbl} {opt_type}"
        return f"{name} {strike_lbl} {opt_type}"

    def _ensure_option_subscriptions(self, symbol: str) -> None:
        nfo_tokens: List[str] = []
        to_seed: List[str] = []

        # Pinned open paper-trading option contracts (survive restart & relogin)
        if self._pinned_opt_contracts:
            for tok, (name, strike, opt_type) in self.token_to_opt.items():
                if self._format_opt_contract_name(name, strike, opt_type).upper() in self._pinned_opt_contracts:
                    if tok not in self._subscribed_tokens:
                        nfo_tokens.append(tok)
                    if tok not in self._seeded_nfo_tokens and tok not in self._seeding_in_flight:
                        to_seed.append(tok)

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
            self._last_ws_data_ts = now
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

    def _load_prev_day_baselines(self) -> None:
        today_iso = datetime.now(IST).date().isoformat()
        with self._lock:
            self._baseline_date_iso = today_iso
            self._prev_day_baselines = {}
            self._baseline_dirty_count = 0
            if not BASELINE_CACHE_PATH.exists():
                return
            try:
                payload = json.loads(BASELINE_CACHE_PATH.read_text(encoding="utf-8"))
                if payload.get("date") == today_iso and isinstance(payload.get("baselines"), dict):
                    self._prev_day_baselines = payload["baselines"]
            except Exception as exc:
                logger.warning("Failed reading baseline cache: %s", exc)

    def _save_prev_day_baselines(self) -> None:
        with self._lock:
            payload = {
                "date": self._baseline_date_iso or datetime.now(IST).date().isoformat(),
                "baselines": dict(self._prev_day_baselines),
            }
            self._baseline_dirty_count = 0
        try:
            BASELINE_CACHE_PATH.write_text(json.dumps(payload), encoding="utf-8")
        except Exception as exc:
            logger.warning("Failed saving baseline cache: %s", exc)

    def _load_strategy_cache(self) -> None:
        now_ist = datetime.now(IST)
        win = _strategy_window_state(now_ist)
        today_iso = now_ist.date().isoformat()
        if win in ("waiting_919", "live_919") or not STRATEGY_CACHE_PATH.exists():
            return
        try:
            payload = json.loads(STRATEGY_CACHE_PATH.read_text(encoding="utf-8"))
            entries = payload.get("entries")
            if not isinstance(entries, dict):
                return
            keep_date = today_iso if win == "post_920" else None
            def _strat_iso(v: object) -> str:
                if not isinstance(v, dict):
                    return ""
                iso = str(v.get("first_date_iso") or "").strip()
                if iso:
                    return iso
                ft = v.get("first_time")
                if ft:
                    try:
                        return datetime.fromtimestamp(int(ft), tz=IST).date().isoformat()
                    except Exception:
                        pass
                fd = str(v.get("first_date") or "").strip()
                if len(fd) == 10 and fd[4] == "-":
                    return fd
                return ""
            if keep_date is None:
                dates = [d for d in (_strat_iso(v) for v in entries.values()) if d]
                if not dates:
                    return
                max_date = max(dates)
                try:
                    max_dt = datetime.fromisoformat(max_date).date()
                except ValueError:
                    return
                if (now_ist.date() - max_dt).days > 5:
                    return
                keep_date = max_date
            now_ts = time.time()
            loaded = 0
            with self._lock:
                for k, strat in entries.items():
                    if not isinstance(strat, dict) or _strat_iso(strat) != keep_date:
                        continue
                    parts = str(k).split("|")
                    if len(parts) != 3:
                        continue
                    sym, tf, side = parts
                    if tf == "5m" and side in ("gainer", "loser"):
                        if not strat.get("first_date_iso"):
                            strat["first_date_iso"] = keep_date
                        self._strategy_cache[(sym, tf, side)] = (now_ts, strat)
                        loaded += 1
            if loaded:
                logger.info("Loaded %d cached 9:15 strategy entries for %s", loaded, keep_date)
        except Exception as exc:
            logger.warning("Failed reading strategy_915_cache: %s", exc)

    def _save_strategy_cache(self) -> None:
        with self._lock:
            out: Dict[str, Dict] = {}
            for (sym, tf, side), (_ts, strat) in self._strategy_cache.items():
                if (
                    tf == "5m"
                    and isinstance(strat, dict)
                    and strat.get("first_date")
                    and strat.get("source") != "live_919"
                ):
                    out[f"{sym}|{tf}|{side}"] = strat
            self._strategy_dirty_count = 0
        if not out:
            return
        try:
            STRATEGY_CACHE_PATH.write_text(
                json.dumps({"saved_at": int(time.time()), "entries": out}),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("Failed saving strategy_915_cache: %s", exc)

    def _seed_default_strategy_targets(self) -> None:
        """Seed prioritized deduplicated 9:15 targets + Option OI for pre-loaded matches right at boot."""
        with self._lock:
            syms_seen: set[str] = set()
            pool: List[Dict] = []
            for idx_name in ("NIFTY F&O", "NIFTY500 MOMENTUM 50"):
                for sym in INDEX_CONSTITUENTS.get(idx_name, []):
                    if sym in syms_seen:
                        continue
                    tok = self.eq_tokens.get(sym, "")
                    if not tok:
                        continue
                    syms_seen.add(sym)
                    q = self.quotes.get(tok, {"ltp": 0.0, "pct": 0.0})
                    pool.append({"symbol": sym, "token": tok, "ltp": float(q.get("ltp", 0.0) or 0.0), "pct": float(q.get("pct", 0.0) or 0.0)})
            if not pool:
                return
            gainers = sorted(pool, key=lambda x: x["pct"], reverse=True)
            losers = sorted(pool, key=lambda x: x["pct"])
            targets: List[Tuple[str, str, str, str]] = []
            added: set[str] = set()
            for i in range(30):
                if i < len(gainers) and gainers[i]["symbol"] not in added:
                    g = gainers[i]
                    added.add(g["symbol"])
                    targets.append((g["symbol"], g["token"], "5m", "gainer"))
                if i < len(losers) and losers[i]["symbol"] not in added:
                    l = losers[i]
                    added.add(l["symbol"])
                    targets.append((l["symbol"], l["token"], "5m", "loser"))
            for x in sorted(pool, key=lambda z: abs(z["pct"]), reverse=True):
                if x["symbol"] not in added:
                    added.add(x["symbol"])
                    targets.append((x["symbol"], x["token"], "5m", "loser" if x["pct"] < 0 else "gainer"))
            self._strategy_targets = targets

            s_seed_all: List[str] = []
            s_sub_all: List[str] = []
            for x in pool:
                sym = x["symbol"]
                for r_side in ("gainer", "loser"):
                    hit = self._strategy_cache.get((sym, "5m", r_side))
                    if hit and isinstance(hit[1], dict) and hit[1].get("matched"):
                        _, _, _, _, ss, sb = self._eval_stock_otm3_oi(sym, x["ltp"], r_side)
                        s_seed_all.extend(ss)
                        s_sub_all.extend(sb)
            if s_seed_all or s_sub_all:
                self._ensure_nfo_tokens_seeded_and_subscribed(s_seed_all, s_sub_all)

    def _record_baseline_from_candles(self, symbol: str, candles: List[Dict], tf: str) -> None:
        if not symbol or tf != "5m" or not candles:
            return
        now_ist = datetime.now(IST)
        today = now_ist.date()
        today_iso = today.isoformat()
        base = extract_prev_day_baseline(candles, target_date=today)
        if not base:
            return
        need_save = False
        with self._lock:
            if self._baseline_date_iso != today_iso:
                self._baseline_date_iso = today_iso
                self._prev_day_baselines.clear()
                self._baseline_dirty_count = 0
            if symbol not in self._prev_day_baselines or self._prev_day_baselines[symbol] != base:
                self._prev_day_baselines[symbol] = base
                self._baseline_dirty_count += 1
                if self._baseline_dirty_count >= 10:
                    need_save = True
        if need_save:
            self._save_prev_day_baselines()

    def _build_live_915_bar(self, token: str, now_ist: datetime) -> Optional[Dict]:
        """Build today's live 09:15 5m OHLCV bar from exchange quote + 1m WS bars."""
        if not token:
            return None
        q = self.quotes.get(token)
        if not q:
            return None
        ltp = float(q.get("ltp") or 0.0)
        if ltp <= 0:
            return None

        open_d = float(q.get("open_day") or 0.0)
        high_d = float(q.get("high_day") or 0.0)
        low_d = float(q.get("low_day") or 0.0)
        day_vol = int(q.get("volume") or 0)

        t_915 = int(now_ist.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
        t_920 = t_915 + 300
        ws_bars = [
            b for b in self._ws_1m_bars.get(token, ())
            if t_915 <= int(b.get("time", 0)) < t_920
        ]

        if open_d > 0:
            o = open_d
            h = max(high_d, ltp, o)
            l = min(x for x in (low_d, ltp, o) if x > 0)
            cl = float(ws_bars[-1]["close"]) if ws_bars else ltp
            if ws_bars:
                h = max(h, max(float(b["high"]) for b in ws_bars))
                l = min(l, min(float(b["low"]) for b in ws_bars))
            vol = max(day_vol, sum(int(b.get("volume", 0)) for b in ws_bars))
        elif ws_bars:
            o = float(ws_bars[0]["open"])
            h = max(float(b["high"]) for b in ws_bars)
            l = min(float(b["low"]) for b in ws_bars)
            cl = float(ws_bars[-1]["close"])
            vol = max(day_vol, sum(int(b.get("volume", 0)) for b in ws_bars))
        else:
            o = h = l = cl = ltp
            vol = day_vol

        return {
            "time": t_915,
            "open": round(o, 2),
            "high": round(h, 2),
            "low": round(l, 2),
            "close": round(cl, 2),
            "volume": int(vol),
        }

    def _refresh_all_nse_quotes_fast(self) -> None:
        """Fast REST quote refresh across all tracked NSE symbols right at 09:19 IST."""
        if not self.smart_api:
            return
        with self._lock:
            all_nse = [INDEX_TOKENS["NIFTY 50"]["token"], INDEX_TOKENS["BANK NIFTY"]["token"]] + list(self.eq_tokens.values())
        for i in range(0, len(all_nse), 50):
            if self._stop_event.is_set():
                return
            batch = all_nse[i:i + 50]
            try:
                res = self.smart_api.getMarketData("FULL", {"NSE": batch})
                self._ingest_market_data_items((res or {}).get("data", {}).get("fetched", []))
            except Exception as exc:
                logger.warning("Fast 09:19 MarketData batch failed: %s", exc)
            time.sleep(0.08)

    def _fetch_candles_rest(self, exchange: str, token: str, tf: str, is_chart: bool = False, fast_scan: bool = False) -> List[Dict]:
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
            min_gap = 0.42 if fast_scan else 0.46
            wait_gap = min_gap - (now_locked - self._last_rest_ts)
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
                if _is_token_error(res=res):
                    threading.Thread(target=self._try_relogin, args=(f"getCandleData:{err_code}",), daemon=True).start()
                    return []
                if res and not res.get("status") and (err_code == "AB1021" or "too many" in err_msg or "access rate" in err_msg):
                    self._rate_limit_until = time.time() + 6.0
                    logger.warning("Rate limited on %s:%s:%s (%s), backing off 6s", exchange, token, tf, err_code or err_msg)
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
                safe_exc = _redact_secrets(str(exc))
                if _is_token_error(exc=exc):
                    threading.Thread(target=self._try_relogin, args=("getCandleData_exc",), daemon=True).start()
                msg_str = safe_exc.lower()
                if "access rate" in msg_str or "too many" in msg_str or "ab1021" in msg_str:
                    self._rate_limit_until = time.time() + 6.0
                logger.warning("getCandleData failed for %s:%s:%s: %s", exchange, token, tf, safe_exc)
        return candles

    def _strategy_scanner_loop(self) -> None:
        """Background rate-limited scanner evaluating 09:15 strategy with pre-warming & 09:19 instant trigger."""
        while not self._stop_event.is_set():
            now = time.time()
            if now < self._chart_priority_until or now < self._rate_limit_until:
                self._stop_event.wait(0.5)
                continue

            with self._lock:
                targets = list(self._strategy_targets)
                all_eq_items = list(self.eq_tokens.items())

            now_ist = datetime.now(IST)
            today_iso = now_ist.date().isoformat()
            win = _strategy_window_state(now_ist)

            if win == "waiting_919":
                with self._lock:
                    if self._baseline_date_iso != today_iso:
                        self._baseline_date_iso = today_iso
                        self._prev_day_baselines.clear()
                        self._baseline_dirty_count = 0
                    known = set(self._prev_day_baselines.keys())
                candidate = None
                for sym, tok, _tf, _side in targets:
                    if sym not in known and tok:
                        candidate = (sym, tok)
                        break
                if candidate is None:
                    for sym, tok in all_eq_items:
                        if sym not in known and tok:
                            candidate = (sym, tok)
                            break
                if not candidate:
                    self._stop_event.wait(0.5)
                    continue
                sym, tok = candidate
                candles = self._fetch_candles_rest("NSE", tok, "5m", is_chart=False)
                if candles:
                    with self._lock:
                        cur_day_vol = int(self.quotes.get(tok, {}).get("volume", 0) or 0)
                        self.candles_cache[f"NSE:{tok}:5m"] = (time.time(), candles, cur_day_vol)
                    self._record_baseline_from_candles(sym, candles, "5m")
                self._stop_event.wait(0.25)
                continue

            if win == "live_919":
                trigger_refresh = False
                with self._lock:
                    if self._last_919_quote_refresh_day != today_iso:
                        self._last_919_quote_refresh_day = today_iso
                        trigger_refresh = True
                    elif now_ist.second >= 15 and self._last_919_mid_refresh_day != today_iso:
                        self._last_919_mid_refresh_day = today_iso
                        trigger_refresh = True
                if trigger_refresh:
                    threading.Thread(target=self._refresh_all_nse_quotes_fast, daemon=True, name="Fast-919-Quotes").start()

                missing_item = None
                with self._lock:
                    if self._baseline_date_iso != today_iso:
                        self._baseline_date_iso = today_iso
                        self._prev_day_baselines.clear()
                    for sym, tok, tf, row_side in targets:
                        base = self._prev_day_baselines.get(sym)
                        if base:
                            live_bar = self._build_live_915_bar(tok, now_ist)
                            if live_bar:
                                ltp_now = float(self.quotes.get(tok, {}).get("ltp", 0.0) or 0.0)
                                s_seed_all: List[str] = []
                                s_sub_all: List[str] = []
                                for eval_side in ("gainer", "loser"):
                                    strat = evaluate_915_from_live_bar(base, live_bar, eval_side)
                                    self._strategy_cache[(sym, "5m", eval_side)] = (now, strat)
                                    if strat.get("matched"):
                                        _, _, _, _, s_seed, s_sub = self._eval_stock_otm3_oi(sym, ltp_now, eval_side)
                                        s_seed_all.extend(s_seed)
                                        s_sub_all.extend(s_sub)
                                if s_seed_all or s_sub_all:
                                    self._ensure_nfo_tokens_seeded_and_subscribed(s_seed_all, s_sub_all)
                        elif missing_item is None and tok:
                            missing_item = (sym, tok, tf, row_side)

                if not missing_item:
                    self._stop_event.wait(0.5)
                    continue

                sym, tok, tf, row_side = missing_item
                candles = self._fetch_candles_rest("NSE", tok, "5m", is_chart=False, fast_scan=True)
                if candles:
                    with self._lock:
                        cur_day_vol = int(self.quotes.get(tok, {}).get("volume", 0) or 0)
                        self.candles_cache[f"NSE:{tok}:5m"] = (time.time(), candles, cur_day_vol)
                    self._record_baseline_from_candles(sym, candles, "5m")
                    with self._lock:
                        base = self._prev_day_baselines.get(sym)
                        live_bar = self._build_live_915_bar(tok, now_ist)
                        if base and live_bar:
                            ltp_now = float(self.quotes.get(tok, {}).get("ltp", 0.0) or 0.0)
                            now_done = time.time()
                            s_seed_all = []
                            s_sub_all = []
                            for eval_side in ("gainer", "loser"):
                                strat = evaluate_915_from_live_bar(base, live_bar, eval_side)
                                self._strategy_cache[(sym, "5m", eval_side)] = (now_done, strat)
                                if strat.get("matched"):
                                    _, _, _, _, s_seed, s_sub = self._eval_stock_otm3_oi(sym, ltp_now, eval_side)
                                    s_seed_all.extend(s_seed)
                                    s_sub_all.extend(s_sub)
                            if s_seed_all or s_sub_all:
                                self._ensure_nfo_tokens_seeded_and_subscribed(s_seed_all, s_sub_all)
                self._stop_event.wait(0.02)
                continue

            # post_920 or off_market: evaluate & confirm closed 09:15 bar via REST candles (both sides per fetch!)
            strat_ttl = 21600.0

            next_item = None
            with self._lock:
                for item in targets:
                    sym, tok, tf, row_side = item
                    hit_g = self._strategy_cache.get((sym, tf, "gainer"))
                    hit_l = self._strategy_cache.get((sym, tf, "loser"))
                    g_fresh = bool(
                        hit_g
                        and not (win == "post_920" and hit_g[1].get("source") == "live_919")
                        and (now - hit_g[0]) < strat_ttl
                    )
                    l_fresh = bool(
                        hit_l
                        and not (win == "post_920" and hit_l[1].get("source") == "live_919")
                        and (now - hit_l[0]) < strat_ttl
                    )
                    if not (g_fresh and l_fresh):
                        next_item = item
                        break

            if not next_item:
                if self._strategy_dirty_count > 0:
                    self._save_strategy_cache()
                # Skip T2 option candle prefetching when nobody has viewed Terminal 2 recently
                if (time.time() - self._last_t2_view_ts) > 60.0:
                    self._stop_event.wait(2.0)
                    continue
                # When 9:15 scanner is caught up, prefetch ATM Option candles for ★/★★ & Top 15 rows
                pref = None
                with self._lock:
                    for exch_p, tok_p, tf_p in list(self._option_prefetch_targets):
                        ck_p = f"{exch_p}:{tok_p}:{tf_p}"
                        c_hit = self.candles_cache.get(ck_p)
                        p_ttl = 180.0 if _is_nse_market_open(now_ist) else 3600.0
                        if not c_hit or len(c_hit[1]) <= 1 or (now - c_hit[0]) >= p_ttl:
                            if (now - self._candle_fail_ts.get(ck_p, 0.0)) >= 15.0:
                                pref = (exch_p, tok_p, tf_p, ck_p)
                                break
                if pref:
                    exch_p, tok_p, tf_p, ck_p = pref
                    p_candles = self._fetch_candles_rest(exch_p, tok_p, tf_p, is_chart=False)
                    with self._lock:
                        if p_candles:
                            dv = int(self.quotes.get(tok_p, {}).get("volume", 0) or 0)
                            self.candles_cache[ck_p] = (time.time(), p_candles, dv)
                            self._candle_fail_ts.pop(ck_p, None)
                        else:
                            self._candle_fail_ts[ck_p] = time.time()
                    self._stop_event.wait(0.25)
                    continue
                self._stop_event.wait(1.0)
                continue

            sym, tok, tf, row_side = next_item
            cache_key = f"NSE:{tok}:{tf}"
            with self._lock:
                cached = self.candles_cache.get(cache_key)
                cached_fresh = bool(cached and (now - cached[0]) < strat_ttl)
                if win == "post_920" and cached:
                    cached_dt = datetime.fromtimestamp(cached[0], tz=IST)
                    if cached_dt.date() == now_ist.date() and (cached_dt.hour, cached_dt.minute, cached_dt.second) < (9, 20, 5):
                        cached_fresh = False
                candles = list(cached[1]) if cached_fresh else None
                cur_day_vol = int(self.quotes.get(tok, {}).get("volume", 0) or 0)

            if candles is None:
                candles = self._fetch_candles_rest("NSE", tok, tf, is_chart=False)
                if candles:
                    with self._lock:
                        self.candles_cache[cache_key] = (time.time(), candles, cur_day_vol)
                    self._record_baseline_from_candles(sym, candles, tf)
                    self._stop_event.wait(0.02)
                else:
                    self._stop_event.wait(0.4)

            if candles:
                strat_g = evaluate_915_strategy(candles, "gainer")
                strat_l = evaluate_915_strategy(candles, "loser")
                now_done = time.time()
                need_save = False
                with self._lock:
                    self._strategy_cache[(sym, tf, "gainer")] = (now_done, strat_g)
                    self._strategy_cache[(sym, tf, "loser")] = (now_done, strat_l)
                    if strat_g.get("first_date") or strat_l.get("first_date"):
                        self._strategy_dirty_count += 1
                        if self._strategy_dirty_count >= 12:
                            need_save = True
                    ltp_now = float(self.quotes.get(tok, {}).get("ltp", 0.0) or 0.0)
                    s_seed_all = []
                    s_sub_all = []
                    if strat_g.get("matched"):
                        _, _, _, _, ss, sb = self._eval_stock_otm3_oi(sym, ltp_now, "gainer")
                        s_seed_all.extend(ss)
                        s_sub_all.extend(sb)
                    if strat_l.get("matched"):
                        _, _, _, _, ss, sb = self._eval_stock_otm3_oi(sym, ltp_now, "loser")
                        s_seed_all.extend(ss)
                        s_sub_all.extend(sb)
                    if s_seed_all or s_sub_all:
                        self._ensure_nfo_tokens_seeded_and_subscribed(s_seed_all, s_sub_all)
                if need_save:
                    self._save_strategy_cache()
            elif time.time() >= self._rate_limit_until and time.time() >= self._chart_priority_until:
                with self._lock:
                    now_fail = time.time()
                    if (sym, tf, "gainer") not in self._strategy_cache:
                        self._strategy_cache[(sym, tf, "gainer")] = (now_fail, {"matched": False, "side": "gainer"})
                    if (sym, tf, "loser") not in self._strategy_cache:
                        self._strategy_cache[(sym, tf, "loser")] = (now_fail, {"matched": False, "side": "loser"})

    def _enqueue_priority_candle(self, exchange: str, token: str, tf: str) -> None:
        if not token or not self.smart_api:
            return
        cache_key = f"{exchange}:{token}:{tf}"
        with self._lock:
            self._chart_priority_until = time.time() + 2.5
            if cache_key in self._priority_candle_inflight:
                return
            item = (exchange, token, tf)
            try:
                self._priority_candle_queue.remove(item)
            except ValueError:
                pass
            self._priority_candle_queue.append(item)
        self._priority_candle_event.set()

    def _priority_candle_worker(self) -> None:
        """LIFO background fetcher so the most recently hovered/clicked stock loads first without blocking WS."""
        while not self._stop_event.is_set():
            self._priority_candle_event.wait(0.5)
            self._priority_candle_event.clear()
            while not self._stop_event.is_set():
                with self._lock:
                    if not self._priority_candle_queue:
                        break
                    exch, tok, tf = self._priority_candle_queue.pop()
                    cache_key = f"{exch}:{tok}:{tf}"
                    if cache_key in self._priority_candle_inflight:
                        continue
                    self._priority_candle_inflight.add(cache_key)
                try:
                    now = time.time()
                    if now < self._rate_limit_until:
                        wait_s = min(1.5, max(0.2, self._rate_limit_until - now))
                        self._stop_event.wait(wait_s)
                    fetched = self._fetch_candles_rest(exch, tok, tf, is_chart=True)
                    sym_name = ""
                    with self._lock:
                        if fetched:
                            dv = int(self.quotes.get(tok, {}).get("volume", 0) or 0)
                            self.candles_cache[cache_key] = (time.time(), fetched, dv)
                            self._candle_fail_ts.pop(cache_key, None)
                            if exch == "NSE" and tf == "5m":
                                sym_name = self.token_to_eq.get(tok, "")
                        else:
                            self._candle_fail_ts[cache_key] = time.time()
                    if fetched and sym_name:
                        self._record_baseline_from_candles(sym_name, fetched, tf)
                finally:
                    with self._lock:
                        self._priority_candle_inflight.discard(cache_key)

    def _get_candles(self, exchange: str, token: str, timeframe: str, fallback_ltp: float, blocking: bool = True) -> List[Dict]:
        """Fetch historical 7-day candles without holding _lock and stitch live 1s Angel One WS OHLCV."""
        tf = normalize_timeframe(timeframe)
        cache_key = f"{exchange}:{token}:{tf}"
        now = time.time()
        now_ist = datetime.now(IST)
        is_open = _is_nse_market_open(now_ist)
        ttl = (90.0 if tf in ("1m", "3m") else 180.0) if is_open else 3600.0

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
                if cached:
                    candles = [dict(c) for c in cached[1]]
                    fetch_day_vol = int(cached[2]) if len(cached) > 2 else 0

        if need_fetch and not blocking:
            self._enqueue_priority_candle(exchange, token, tf)
            need_fetch = False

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
                    if exchange == "NSE" and tf == "5m":
                        sym_name = self.token_to_eq.get(token, "")
                        need_base = True
                    else:
                        sym_name = ""
                        need_base = False
                else:
                    need_base = False
                    sym_name = ""
                    self._candle_fail_ts[cache_key] = time.time()
                    cached = self.candles_cache.get(cache_key)
                    if cached:
                        candles = [dict(c) for c in cached[1]]
                        fetch_day_vol = int(cached[2]) if len(cached) > 2 else 0
            if need_base and sym_name:
                self._record_baseline_from_candles(sym_name, fetched, tf)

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

                nfo_lot = 1
                if exchange == "NFO":
                    if token == self.nifty_fut_token:
                        nfo_lot = max(1, int(self.nifty_fut_lotsize or 65))
                    else:
                        opt_meta = self.token_to_opt.get(token)
                        if opt_meta:
                            nfo_lot = max(1, int(self.lotsize_by_name.get(opt_meta[0], 1) or 1))

                for bt in sorted(agg.keys()):
                    wb = agg[bt]
                    end_dv = wb.pop("end_day_vol", 0)
                    wb_vol = int(wb["volume"]) // nfo_lot if nfo_lot > 1 else int(wb["volume"])
                    if candles and bt < candles[-1]["time"]:
                        continue
                    if candles and bt == candles[-1]["time"]:
                        last = dict(candles[-1])
                        rest_v = int(last.get("volume", 0))
                        raw_delta_v = max(0, end_dv - fetch_day_vol) if fetch_day_vol > 0 and end_dv >= fetch_day_vol else 0
                        delta_v = raw_delta_v // nfo_lot if nfo_lot > 1 else raw_delta_v
                        last["high"] = max(float(last["high"]), wb["high"])
                        last["low"] = min(float(last["low"]), wb["low"])
                        last["close"] = wb["close"]
                        last["volume"] = max(rest_v + delta_v, wb_vol)
                        candles[-1] = last
                    else:
                        wb["volume"] = wb_vol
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

    def _load_nifty_oi_cache(self) -> None:
        if not NIFTY_OI_CACHE_PATH.exists():
            return
        try:
            payload = json.loads(NIFTY_OI_CACHE_PATH.read_text(encoding="utf-8"))
            exp = str(payload.get("expiry", "") or "")
            series = payload.get("series") or {}
            saved_at = float(payload.get("saved_at", 0.0) or 0.0)
            if not exp or not isinstance(series, dict):
                return
            now = time.time()
            with self._lock:
                for k, rows in series.items():
                    parts = str(k).split("|")
                    if len(parts) != 2:
                        continue
                    strike = int(parts[0])
                    opt_t = parts[1]
                    if isinstance(rows, list) and rows:
                        self._nifty_opt_oi_hist[(exp, strike, opt_t)] = {int(r[0]): float(r[1]) for r in rows}
                        self._nifty_opt_oi_fetched_ts[(exp, strike, opt_t)] = saved_at if (now - saved_at) < 43200.0 else 0.0
        except Exception as exc:
            logger.warning("Failed reading nifty_oi_cache: %s", exc)

    def _save_nifty_oi_cache(self, exp: str) -> None:
        if not exp:
            return
        with self._lock:
            series: Dict[str, List] = {}
            for (k_exp, st, ot), ts_map in self._nifty_opt_oi_hist.items():
                if k_exp == exp and ts_map:
                    series[f"{st}|{ot}"] = [[int(t), float(v)] for t, v in sorted(ts_map.items())]
            payload = {"expiry": exp, "saved_at": time.time(), "series": series}
        try:
            NIFTY_OI_CACHE_PATH.write_text(json.dumps(payload), encoding="utf-8")
        except Exception as exc:
            logger.warning("Failed saving nifty_oi_cache: %s", exc)

    def _fetch_option_oi_rest(self, token: str, lookback_days: int = 7) -> Dict[int, float]:
        if not self.smart_api or not token:
            return {}
        now = time.time()
        if now < self._rate_limit_until or now < self._chart_priority_until:
            return {}
        out: Dict[int, float] = {}
        with self._rest_rate_lock:
            now_locked = time.time()
            if now_locked < self._rate_limit_until or now_locked < self._chart_priority_until:
                return {}
            wait_gap = 0.55 - (now_locked - self._last_rest_ts)
            if wait_gap > 0:
                time.sleep(wait_gap)
            self._last_rest_ts = time.time()
            now_ist = datetime.now(IST)
            try:
                from_ist = (now_ist - timedelta(days=lookback_days)).replace(hour=9, minute=15, second=0, microsecond=0)
                res = self.smart_api.getOIData({
                    "exchange": "NFO",
                    "symboltoken": str(token),
                    "interval": "ONE_MINUTE",
                    "fromdate": from_ist.strftime("%Y-%m-%d %H:%M"),
                    "todate": now_ist.strftime("%Y-%m-%d %H:%M"),
                })
                err_code = str((res or {}).get("errorcode", "") or "")
                err_msg = str((res or {}).get("message", "") or "").lower()
                if _is_token_error(res=res):
                    threading.Thread(target=self._try_relogin, args=(f"getOIData:{err_code}",), daemon=True).start()
                    return {}
                if res and not res.get("status") and (err_code == "AB1021" or "too many" in err_msg or "access rate" in err_msg):
                    self._rate_limit_until = time.time() + 6.0
                    logger.warning("Rate limited on getOIData %s, backing off 6s", token)
                    return {}
                rows = (res or {}).get("data") or []
                for r in rows:
                    dt = datetime.fromisoformat(r["time"])
                    out[int(dt.timestamp())] = float(r.get("oi", 0.0) or 0.0)
            except Exception as exc:
                safe_exc = _redact_secrets(str(exc))
                if _is_token_error(exc=exc):
                    threading.Thread(target=self._try_relogin, args=("getOIData_exc",), daemon=True).start()
                msg_str = safe_exc.lower()
                if "access rate" in msg_str or "too many" in msg_str or "ab1021" in msg_str:
                    self._rate_limit_until = time.time() + 6.0
                logger.warning("getOIData failed for NFO:%s: %s", token, safe_exc)
        return out

    def _nifty_oi_loader_loop(self) -> None:
        """Background daemon fetching 1m historical OI for NIFTY 3-OTM candidate signal strikes."""
        dirty_count = 0
        last_exp = ""
        while not self._stop_event.is_set():
            now = time.time()
            now_ist = datetime.now(IST)
            today_iso = now_ist.date().isoformat()
            # Daily expiry rollover check: only mark _scrip_loaded_date inside _refresh_scrip_master_bg() on success; retry every 5m on failure
            if today_iso != self._scrip_loaded_date and self._scrip_loaded_date and (now - self._scrip_refresh_attempt_ts) >= 300.0:
                self._scrip_refresh_attempt_ts = now
                threading.Thread(target=self._refresh_scrip_master_bg, daemon=True, name="ScripMaster-Rollover").start()
            market_open = _is_nse_market_open(now_ist)
            # ALWAYS evaluate live Nifty 5m & 15m PDH/PDL bot signals from RAM even during REST rate-limit backoff
            if market_open:
                self._refresh_nifty_signal_bg()
            if now < self._chart_priority_until or now < self._rate_limit_until:
                self._stop_event.wait(0.6)
                continue

            ttl = 180.0 if market_open else 43200.0
            with self._lock:
                # Continuously capture live 1m 3-OTM NIFTY OI & keep moving strikes subscribed even when on Terminal 2
                if market_open:
                    nifty_ltp = float(self.quotes.get(INDEX_TOKENS["NIFTY 50"]["token"], {}).get("ltp", 0.0) or 0.0)
                    if nifty_ltp > 0:
                        oc_now = self._build_4col_option_chain("NIFTY", nifty_ltp)
                        l_ce = float(oc_now.get("call_otm3_oi_sum", 0) or 0)
                        l_pe = float(oc_now.get("put_otm3_oi_sum", 0) or 0)
                        if l_ce > 0 or l_pe > 0:
                            ts_1m = _align_ist_bar_ts(time.time(), "1m")
                            self._live_nifty_otm3_oi[ts_1m] = (l_ce, l_pe)
                        self._ensure_option_subscriptions(self._active_symbol)
                exp = self.expiry_by_name.get("NIFTY", "")
                targets = list(self._nifty_oi_targets)
                next_pair = None
                next_tok = ""
                if exp:
                    for st, ot in targets:
                        key = (exp, int(st), ot)
                        fetched_ts = self._nifty_opt_oi_fetched_ts.get(key, 0.0)
                        if not fetched_ts or (now - fetched_ts) >= ttl:
                            row = self.nfo_options.get(("NIFTY", float(st), ot))
                            if row and row.get("token"):
                                next_pair = (int(st), ot)
                                next_tok = str(row["token"])
                                break

            if not next_pair or not next_tok:
                if dirty_count > 0 and last_exp:
                    self._save_nifty_oi_cache(last_exp)
                    dirty_count = 0
                self._stop_event.wait(1.5)
                continue

            data = self._fetch_option_oi_rest(next_tok, lookback_days=7)
            if data:
                with self._lock:
                    self._nifty_opt_oi_hist[(exp, next_pair[0], next_pair[1])] = data
                    self._nifty_opt_oi_fetched_ts[(exp, next_pair[0], next_pair[1])] = time.time()
                dirty_count += 1
                last_exp = exp
                if dirty_count >= 6:
                    self._save_nifty_oi_cache(exp)
                    dirty_count = 0
            else:
                self._stop_event.wait(0.9)

    def _refresh_nifty_signal_bg(self) -> None:
        """Compute the 3 proven NIFTY bot signals independently of UI Price View filters:
        1) 15m PDH/PDL Breakout (feeds both nifty_pdh_50 and nifty_pdh_75)
        2) 5m 9EMA + Vol(>prev 2) + RSI(14) (feeds nifty_signal)
        """
        try:
            now_ist = datetime.now(IST)
            if not _is_nse_market_open(now_ist):
                return
            today_iso = now_ist.date().isoformat()
            n_tok = INDEX_TOKENS["NIFTY 50"]["token"]
            with self._lock:
                nifty_ltp = float(self.quotes.get(n_tok, {}).get("ltp") or 0.0)
                fut_tok = self.nifty_fut_token
            if nifty_ltp <= 0:
                return

            # 1) 5m Nifty + Futures volume -> 9EMA + Vol(>prev 2) + RSI(14) signal (1:2 RR, matching 41d backtest)
            from app.indicators import compute_ema, compute_rsi
            c5 = [dict(c) for c in self._get_candles("NSE", n_tok, "5m", nifty_ltp, blocking=False)]
            if fut_tok and c5:
                fut5 = self._get_candles("NFO", fut_tok, "5m", nifty_ltp, blocking=False)
                f_vol5 = {c["time"]: int(c.get("volume") or 0) for c in fut5}
                for c in c5:
                    if not c.get("volume"):
                        c["volume"] = f_vol5.get(c["time"], 0)
            sig_5m = None
            if len(c5) >= 20:
                closes = [float(c["close"]) for c in c5]
                ema9 = compute_ema(closes, 9)
                rsi14 = compute_rsi(closes, 14)
                dts5 = [datetime.fromtimestamp(int(c["time"]), tz=IST) for c in c5]
                # Check last closed candle (index -2) during live market
                i = len(c5) - 2
                if (
                    i >= 2
                    and dts5[i].date().isoformat() == today_iso
                    and dts5[i - 1].date().isoformat() == today_iso
                    and dts5[i - 2].date().isoformat() == today_iso
                    and (9, 20) <= (dts5[i].hour, dts5[i].minute) < (14, 45)
                    and ema9[i] is not None
                    and rsi14[i] is not None
                ):
                    v = float(c5[i].get("volume") or 0)
                    if v > 0 and v > float(c5[i - 1].get("volume") or 0) and v > float(c5[i - 2].get("volume") or 0):
                        o, h, l, cl = float(c5[i]["open"]), float(c5[i]["high"]), float(c5[i]["low"]), float(c5[i]["close"])
                        e, r = float(ema9[i]), float(rsi14[i])
                        if cl > o and o < e and cl > e and r > 50.0:
                            risk = cl - (l - 5.0)
                            if risk > 0:
                                sig_5m = {
                                    "side": "LONG",
                                    "outcome": "ACTIVE",
                                    "entry_time": int(c5[i]["time"]) + 300,
                                    "bar_time": int(c5[i]["time"]),
                                    "entry": round(cl, 2),
                                    "sl": round(l - 5.0, 2),
                                    "target": round(cl + 2.0 * risk, 2),
                                }
                        elif cl < o and o > e and cl < e and r < 50.0:
                            risk = (h + 5.0) - cl
                            if risk > 0:
                                sig_5m = {
                                    "side": "SHORT",
                                    "outcome": "ACTIVE",
                                    "entry_time": int(c5[i]["time"]) + 300,
                                    "bar_time": int(c5[i]["time"]),
                                    "entry": round(cl, 2),
                                    "sl": round(h + 5.0, 2),
                                    "target": round(cl - 2.0 * risk, 2),
                                }

            # 2) 15m Nifty -> PDH / PDL Breakout (09:25-13:30 IST, matching 61d backtest)
            c15 = [dict(c) for c in self._get_candles("NSE", n_tok, "15m", nifty_ltp, blocking=False)]
            sig_pdh = None
            if len(c15) >= 10:
                by_day: Dict[str, List[Dict]] = {}
                for bar in c15:
                    dk = datetime.fromtimestamp(int(bar["time"]), tz=IST).date().isoformat()
                    by_day.setdefault(dk, []).append(bar)
                dks = sorted(by_day.keys())
                if today_iso in by_day and dks.index(today_iso) >= 1:
                    prev_dk = dks[dks.index(today_iso) - 1]
                    prev_bars = by_day[prev_dk]
                    pdh = max(float(b["high"]) for b in prev_bars)
                    pdl = min(float(b["low"]) for b in prev_bars)
                    today_bars = by_day[today_iso]
                    # Evaluate only closed 15m bars today (exclude currently forming last bar; 13:15 bar closes at 13:30 cutoff)
                    for bar in today_bars[:-1]:
                        bdt = datetime.fromtimestamp(int(bar["time"]), tz=IST)
                        if not ((9, 25) <= (bdt.hour, bdt.minute) <= (13, 15)):
                            continue
                        cl, op = float(bar["close"]), float(bar["open"])
                        if cl > pdh and op <= pdh:
                            sig_pdh = {
                                "side": "LONG",
                                "outcome": "ACTIVE",
                                "entry_time": int(bar["time"]) + 900,
                                "bar_time": int(bar["time"]),
                                "entry": round(cl, 2),
                                "pdh": round(pdh, 2),
                                "pdl": round(pdl, 2),
                            }
                            break
                        if cl < pdl and op >= pdl:
                            sig_pdh = {
                                "side": "SHORT",
                                "outcome": "ACTIVE",
                                "entry_time": int(bar["time"]) + 900,
                                "bar_time": int(bar["time"]),
                                "entry": round(cl, 2),
                                "pdh": round(pdh, 2),
                                "pdl": round(pdl, 2),
                            }
                            break

            # PDH/PDL stopped per user request; keep only Strategy A (5m Nifty 9EMA+Vol+RSI)
            with self._lock:
                self._bot_nifty_5m_sig = sig_5m
                self._bot_nifty_pdh_sig = None
                self._bot_nifty_sig = sig_5m
        except Exception as exc:
            logger.warning("Background Nifty signal refresh failed: %s", _redact_secrets(str(exc)))

    def _build_nifty_oi_by_time(
        self,
        candles: List[Dict],
        tf: str,
        live_oc: Dict,
    ) -> Tuple[Dict[int, Tuple[float, float]], Dict]:
        """Build {candle_time: (ce_otm3_oi_sum, pe_otm3_oi_sum)} using cached historical OI + live WS OI."""
        exp = self.expiry_by_name.get("NIFTY", "")
        step_sec = TIMEFRAME_CONFIG[tf]["seconds"]
        now_1m_ts = _align_ist_bar_ts(time.time(), "1m")
        live_ce = float((live_oc or {}).get("call_otm3_oi_sum", 0) or 0)
        live_pe = float((live_oc or {}).get("put_otm3_oi_sum", 0) or 0)
        if live_ce > 0 or live_pe > 0:
            self._live_nifty_otm3_oi[now_1m_ts] = (live_ce, live_pe)
            if len(self._live_nifty_otm3_oi) > 1000:
                oldest = sorted(self._live_nifty_otm3_oi.keys())[:200]
                for k in oldest:
                    self._live_nifty_otm3_oi.pop(k, None)

        pairs = collect_candidate_pairs(candles)
        if pairs:
            atm_now = float((live_oc or {}).get("atm_strike", 0) or 0)
            if atm_now > 0:
                pairs = sorted(pairs, key=lambda p: (abs(float(p[0]) - atm_now), p[1]))
            self._nifty_oi_targets = pairs

        loaded_pairs = 0
        for st, ot in pairs:
            if self._nifty_opt_oi_hist.get((exp, int(st), ot)):
                loaded_pairs += 1
        total_pairs = len(pairs)
        oi_status = {
            "loaded": loaded_pairs,
            "total": total_pairs,
            "ready": bool(total_pairs > 0 and loaded_pairs >= total_pairs),
            "expiry": exp or "--",
        }

        oi_by_time: Dict[int, Tuple[float, float]] = {}
        last_bar_t = int(candles[-1]["time"]) if candles else 0
        for c in candles:
            bar_t = int(c["time"])
            close_min_ts = bar_t + max(0, step_sec - 60)
            atm = int(round(float(c["close"]) / 50.0) * 50)
            # 1) Exact timestamp match across all 3 CE + 3 PE historical contracts
            ce_exact = 0.0
            pe_exact = 0.0
            ce_exact_ok = 0
            pe_exact_ok = 0
            for off in (50, 100, 150):
                ce_map = self._nifty_opt_oi_hist.get((exp, atm + off, "CE"))
                if ce_map:
                    v = ce_map.get(close_min_ts)
                    if v is not None:
                        ce_exact += v
                        ce_exact_ok += 1
                pe_map = self._nifty_opt_oi_hist.get((exp, atm - off, "PE"))
                if pe_map:
                    v = pe_map.get(close_min_ts)
                    if v is not None:
                        pe_exact += v
                        pe_exact_ok += 1
            if ce_exact_ok == 3 and pe_exact_ok == 3:
                oi_by_time[bar_t] = (ce_exact, pe_exact)
                continue

            # 2) Prefer exact real-time 1s WS Option Chain OI over 1m-stale REST fallback
            if close_min_ts in self._live_nifty_otm3_oi:
                oi_by_time[bar_t] = self._live_nifty_otm3_oi[close_min_ts]
                continue
            if bar_t == last_bar_t and (live_ce > 0 or live_pe > 0):
                oi_by_time[bar_t] = (live_ce, live_pe)
                continue

            # 3) Fallback up to -2 min in historical OI if neither exact hist nor live WS exists
            ce_sum = 0.0
            pe_sum = 0.0
            ce_ok = 0
            pe_ok = 0
            for off in (50, 100, 150):
                ce_map = self._nifty_opt_oi_hist.get((exp, atm + off, "CE"))
                if ce_map:
                    for dt_s in (0, -60, -120):
                        v = ce_map.get(close_min_ts + dt_s)
                        if v is not None:
                            ce_sum += v
                            ce_ok += 1
                            break
                pe_map = self._nifty_opt_oi_hist.get((exp, atm - off, "PE"))
                if pe_map:
                    for dt_s in (0, -60, -120):
                        v = pe_map.get(close_min_ts + dt_s)
                        if v is not None:
                            pe_sum += v
                            pe_ok += 1
                            break
            if ce_ok == 3 and pe_ok == 3:
                oi_by_time[bar_t] = (ce_sum, pe_sum)

        return oi_by_time, oi_status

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
            "has_data": bool(rows),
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

    def _eval_stock_otm3_oi(
        self, symbol: str, spot_ltp: float, row_side: str
    ) -> Tuple[bool, int, int, bool, List[str], List[str]]:
        """Check 3-OTM Stock Option OI bias for a 9:15-matched stock and collect unseeded/unsubscribed tokens."""
        atm, ce_otm, pe_otm = self._get_atm_and_otm_strikes(symbol, spot_ltp)
        if atm is None:
            return False, 0, 0, False, [], []
        ce_oi = 0
        pe_oi = 0
        to_seed: List[str] = []
        to_sub: List[str] = []
        for s in ce_otm:
            r = self.nfo_options.get((symbol, s, "CE"))
            if r:
                tok = str(r["token"])
                ce_oi += int(self.quotes.get(tok, {}).get("oi", 0) or 0)
                if tok not in self._seeded_nfo_tokens and tok not in self._seeding_in_flight:
                    to_seed.append(tok)
                if tok not in self._subscribed_tokens:
                    to_sub.append(tok)
        for s in pe_otm:
            r = self.nfo_options.get((symbol, s, "PE"))
            if r:
                tok = str(r["token"])
                pe_oi += int(self.quotes.get(tok, {}).get("oi", 0) or 0)
                if tok not in self._seeded_nfo_tokens and tok not in self._seeding_in_flight:
                    to_seed.append(tok)
                if tok not in self._subscribed_tokens:
                    to_sub.append(tok)
        has_oi = (ce_oi > 0) or (pe_oi > 0)
        if row_side == "loser":
            oi_ok = has_oi and (ce_oi > pe_oi)
        else:
            oi_ok = has_oi and (pe_oi > ce_oi)
        return oi_ok, ce_oi, pe_oi, True, to_seed, to_sub

    def _ensure_nfo_tokens_seeded_and_subscribed(self, seed_tokens: List[str], sub_tokens: List[str]) -> None:
        """Non-blocking seed (REST FULL in batches of 50) + live WS SNAP_QUOTE subscribe (capped at 950 total)."""
        uniq_seed = list(dict.fromkeys(
            t for t in seed_tokens if t and t not in self._seeded_nfo_tokens and t not in self._seeding_in_flight
        ))
        if uniq_seed:
            self._seeding_in_flight.update(uniq_seed)
            threading.Thread(target=self._seed_nfo_tokens_bg, args=(uniq_seed,), daemon=True).start()

        if sub_tokens and self.sws and self._ws_open:
            uniq_sub = list(dict.fromkeys(t for t in sub_tokens if t and t not in self._subscribed_tokens))
            avail = max(0, 950 - len(self._subscribed_tokens))
            sub_slice = uniq_sub[:avail]
            if sub_slice:
                try:
                    self.sws.subscribe("opt_snap", SmartWebSocketV2.SNAP_QUOTE, [
                        {"exchangeType": SmartWebSocketV2.NSE_FO, "tokens": sub_slice}
                    ])
                    self._subscribed_tokens.update(sub_slice)
                except Exception as exc:
                    logger.warning("Matched stock option WS subscribe failed: %s", exc)

    def _attach_strategy_flags(self, items: List[Dict], row_side: str, tf: str) -> List[Dict]:
        """Evaluate cached candles or live 09:19 bars, attach ★ / ★★ (+3-OTM Option OI), pin to top, and renumber ranks 1..N."""
        now = time.time()
        now_ist = datetime.now(IST)
        today_iso = now_ist.date().isoformat()
        win = _strategy_window_state(now_ist)
        baselines_valid = self._baseline_date_iso == today_iso

        out = []
        batch_seed: List[str] = []
        batch_sub: List[str] = []
        for idx_rank, x in enumerate(items, 1):
            sym = x["symbol"]
            if win == "waiting_919":
                strat = {"matched": False, "side": row_side, "waiting_919": True, "reason": "Starts at 09:19 IST"}
                out.append({"rank": idx_rank, **x, "star": False, "double_star": False, "stars": 0, "strategy": strat})
                continue

            strat = None
            if win == "live_919" and baselines_valid and sym in self._prev_day_baselines:
                tok = self.eq_tokens.get(sym, "")
                live_bar = self._build_live_915_bar(tok, now_ist)
                if live_bar:
                    strat = evaluate_915_from_live_bar(self._prev_day_baselines[sym], live_bar, row_side)
                    self._strategy_cache[(sym, "5m", row_side)] = (now, strat)
                    if tf != "5m":
                        self._strategy_cache[(sym, tf, row_side)] = (now, strat)

            if strat is None:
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

            if strat.get("matched"):
                oi_ok, ce_oi, pe_oi, has_fno, s_seed, s_sub = self._eval_stock_otm3_oi(
                    sym, float(x.get("ltp", 0.0) or 0.0), row_side
                )
                stars = 2 if oi_ok else 1
                strat_out = dict(strat)
                strat_out["stars"] = stars
                strat_out["double_star"] = (stars == 2)
                strat_out["oi_confirmed"] = oi_ok
                strat_out["has_fno"] = has_fno
                strat_out["call_otm3_oi_sum"] = ce_oi
                strat_out["put_otm3_oi_sum"] = pe_oi
                batch_seed.extend(s_seed)
                batch_sub.extend(s_sub)
            else:
                stars = 0
                strat_out = strat

            out.append({
                "rank": idx_rank,
                **x,
                "star": stars >= 1,
                "double_star": stars == 2,
                "stars": stars,
                "strategy": strat_out,
            })

        if batch_seed or batch_sub:
            self._ensure_nfo_tokens_seeded_and_subscribed(batch_seed, batch_sub)

        out.sort(key=lambda r: -int(r.get("stars", 0)))
        for rank_num, r in enumerate(out, 1):
            r["rank"] = rank_num
        return out

    def get_snapshot(
        self,
        index_name: str = "NIFTY F&O",
        symbol: str = "BEL",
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
        t_str = str(terminal)
        term_norm = "3" if t_str == "3" else ("1" if t_str == "1" else ("2" if t_str == "2" else "all"))
        need_t1 = term_norm in ("1", "all")
        need_t2 = term_norm in ("2", "all")
        if need_t2:
            self._last_t2_view_ts = time.time()
        if term_norm == "3":
            with self._lock:
                idx_hdr_fast = []
                for name in ("NIFTY 50", "BANK NIFTY", "SENSEX"):
                    q = self.quotes.get(INDEX_TOKENS[name]["token"], {"ltp": 0.0, "change": 0.0, "pct": 0.0})
                    idx_hdr_fast.append({"symbol": name, "ltp": q["ltp"], "change": q["change"], "pct": q["pct"]})
                ws_age = (time.time() - self._last_ws_data_ts) if self._last_ws_data_ts > 0 else 9999.0
                stale_ws = (not self.connected) or (is_nse_market_open(datetime.now(IST)) and ws_age > 15.0)
            return {
                "timestamp": int(time.time()),
                "mode": "live",
                "mode_label": "ANGEL ONE SMARTAPI LIVE",
                "terminal": "3",
                "indices_header": idx_hdr_fast,
                "status_message": self.status_message,
                "stale_ws": stale_ws,
            }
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
        s_tf = normalize_timeframe(spot_tf)
        o_tf = normalize_timeframe(opt_tf)
        s_ct = normalize_candle_type(spot_candle_type)
        o_ct = normalize_candle_type(opt_candle_type)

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

            gainers = sorted(pool_items, key=lambda x: x["pct"], reverse=True)
            losers = sorted(pool_items, key=lambda x: x["pct"])

            side_norm = "loser" if side == "loser" else "gainer"
            active_list = losers if side_norm == "loser" else gainers
            if symbol not in self.eq_tokens and active_list:
                symbol = active_list[0]["symbol"]

            self._ensure_option_subscriptions(symbol)

            nifty_tok = INDEX_TOKENS["NIFTY 50"]["token"]
            nifty_q = dict(self.quotes.get(nifty_tok, {"ltp": 0.0, "change": 0.0, "pct": 0.0}))

            eq_tok = ""
            eq_q = {"ltp": 0.0, "change": 0.0, "pct": 0.0}
            atm = None
            opt_type = "PE" if side_norm == "loser" else "CE"
            atm_opt_tok = ""
            has_fno = False
            atm_opt_q = {"ltp": 0.0, "pct": 0.0}
            if need_t2:
                eq_tok = self.eq_tokens.get(symbol, "")
                eq_q = dict(self.quotes.get(eq_tok, {"ltp": 0.0, "change": 0.0, "pct": 0.0}))
                atm, _, _ = self._get_atm_and_otm_strikes(symbol, eq_q["ltp"])
                atm_opt_row = self.nfo_options.get((symbol, atm, opt_type), {}) if atm is not None else {}
                atm_opt_tok = str(atm_opt_row.get("token", ""))
                has_fno = (symbol in self.strikes_by_name) and bool(atm_opt_tok)
                atm_opt_q = dict(self.quotes.get(atm_opt_tok, {"ltp": 0.0, "pct": 0.0})) if has_fno else {"ltp": 0.0, "pct": 0.0}

        # Instant non-blocking dual-phase fetch: return warm cache or live tick in ~30ms; cold stocks fill via LIFO worker
        nifty_candles = self._get_candles("NSE", nifty_tok, n_tf, nifty_q["ltp"], blocking=False) if need_t1 else []
        if need_t1 and self.nifty_fut_token and nifty_candles:
            nifty_fut_candles = self._get_candles("NFO", self.nifty_fut_token, n_tf, nifty_q["ltp"], blocking=False)
            if nifty_fut_candles:
                vol_by_ts = {int(fc["time"]): int(fc.get("volume", 0)) for fc in nifty_fut_candles}
                for c in nifty_candles:
                    if int(c.get("volume", 0)) == 0:
                        c["volume"] = vol_by_ts.get(int(c["time"]), 0)
        spot_candles = self._get_candles("NSE", eq_tok, s_tf, eq_q["ltp"], blocking=False) if need_t2 else []
        atm_opt_candles = self._get_candles("NFO", atm_opt_tok, o_tf, atm_opt_q["ltp"], blocking=False) if (need_t2 and has_fno) else []

        with self._lock:
            now_ist = datetime.now(IST)
            win = _strategy_window_state(now_ist)
            today_iso = now_ist.date().isoformat()
            scan_tf = "5m"

            # Queue background 9:15 scanner: deduplicated interleaved Top 30 active + opposite, then remaining
            opp_list = gainers if side_norm == "loser" else losers
            opp_side = "gainer" if side_norm == "loser" else "loser"
            ordered_scan: List[Tuple[str, str, str, str]] = []
            seen_scan: set[str] = set()
            for i in range(30):
                if i < len(active_list):
                    sym_a = active_list[i]["symbol"]
                    tok_a = self.eq_tokens.get(sym_a, "")
                    if tok_a and sym_a not in seen_scan:
                        seen_scan.add(sym_a)
                        ordered_scan.append((sym_a, tok_a, scan_tf, side_norm))
                if i < len(opp_list):
                    sym_b = opp_list[i]["symbol"]
                    tok_b = self.eq_tokens.get(sym_b, "")
                    if tok_b and sym_b not in seen_scan:
                        seen_scan.add(sym_b)
                        ordered_scan.append((sym_b, tok_b, scan_tf, opp_side))
            for x in active_list[30:]:
                sym_a = x["symbol"]
                tok_a = self.eq_tokens.get(sym_a, "")
                if tok_a and sym_a not in seen_scan:
                    seen_scan.add(sym_a)
                    ordered_scan.append((sym_a, tok_a, scan_tf, side_norm))
            for x in opp_list[30:]:
                sym_b = x["symbol"]
                tok_b = self.eq_tokens.get(sym_b, "")
                if tok_b and sym_b not in seen_scan:
                    seen_scan.add(sym_b)
                    ordered_scan.append((sym_b, tok_b, scan_tf, opp_side))
            self._strategy_targets = ordered_scan

            idx_hdr = []
            for name in ("NIFTY 50", "BANK NIFTY", "SENSEX"):
                q = self.quotes.get(INDEX_TOKENS[name]["token"], {"ltp": 0.0, "change": 0.0, "pct": 0.0})
                idx_hdr.append({"symbol": name, "ltp": q["ltp"], "change": q["change"], "pct": q["pct"]})

            nifty_index_payload = None
            nifty_oc = None
            n_opt_tok = ""
            n_opt_atm = None
            n_opt_type = "CE"
            n_opt_side = "LONG"
            n_opt_source = "oi_bias"
            n_opt_q: Dict = {"ltp": 0.0, "change": 0.0, "pct": 0.0}
            nifty_sigs = None
            if need_t1:
                nifty_q = dict(self.quotes.get(nifty_tok, nifty_q))
                nifty_oc_live = self._build_4col_option_chain("NIFTY", nifty_q["ltp"], active_opt_type="CE")
                nifty_inds = list(nifty_indicators) if nifty_indicators is not None else ["ema9", "volume"]
                nifty_enriched = self._enrich_cached(f"NSE:{nifty_tok}:{n_tf}", nifty_candles, n_ct, nifty_inds)

                oi_by_time, oi_status = self._build_nifty_oi_by_time(nifty_candles, n_tf, nifty_oc_live)
                last_nc = nifty_candles[-1] if nifty_candles else {}
                sig_cache_key = (
                    len(nifty_candles),
                    last_nc.get("time"),
                    last_nc.get("open"),
                    last_nc.get("high"),
                    last_nc.get("low"),
                    last_nc.get("close"),
                    last_nc.get("volume"),
                    oi_status.get("loaded"),
                    oi_status.get("total"),
                    nifty_oc_live.get("call_otm3_oi_sum"),
                    nifty_oc_live.get("put_otm3_oi_sum"),
                    nv_dir,
                    round(nv_tgt, 2),
                )
                hit_sig = self._nifty_sig_cache.get(n_tf)
                if hit_sig and hit_sig[0] == sig_cache_key:
                    nifty_sigs = hit_sig[1]
                else:
                    nifty_sigs = evaluate_nifty_ema9_oi_signals(
                        nifty_candles,
                        oi_by_time,
                        timeframe=n_tf,
                        is_market_open=_is_nse_market_open(now_ist),
                        oi_status=oi_status,
                        view_dir=nv_dir,
                        view_target=(nv_tgt if nv_tgt > 0 else None),
                    )
                    self._nifty_sig_cache[n_tf] = (sig_cache_key, nifty_sigs)

                # Resolve dynamic Nifty ATM Option (View UP -> CE, View DOWN -> PE, else auto)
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
                    n_opt_side = "SHORT" if nifty_oc_live["call_otm3_oi_sum"] > nifty_oc_live["put_otm3_oi_sum"] else "LONG"
                    n_opt_source = "oi_bias"
                    n_opt_ref_spot = float(nifty_q["ltp"])

                n_opt_type = "CE" if n_opt_side == "LONG" else "PE"
                n_opt_atm, _, _ = self._get_atm_and_otm_strikes("NIFTY", n_opt_ref_spot)
                n_opt_row = self.nfo_options.get(("NIFTY", n_opt_atm, n_opt_type), {}) if n_opt_atm is not None else {}
                n_opt_tok = str(n_opt_row.get("token", ""))
                n_opt_q = dict(self.quotes.get(n_opt_tok, {"ltp": 0.0, "change": 0.0, "pct": 0.0})) if n_opt_tok else n_opt_q

                if n_opt_tok and n_opt_tok not in self._subscribed_tokens and self.sws and self._ws_open:
                    try:
                        self.sws.subscribe("opt_snap", SmartWebSocketV2.SNAP_QUOTE, [
                            {"exchangeType": SmartWebSocketV2.NSE_FO, "tokens": [n_opt_tok]}
                        ])
                        self._subscribed_tokens.add(n_opt_tok)
                    except Exception as exc:
                        logger.warning("Nifty ATM option WS subscribe failed: %s", exc)
                if n_opt_tok and n_opt_tok not in self._seeded_nfo_tokens and n_opt_tok not in self._seeding_in_flight:
                    self._seeding_in_flight.add(n_opt_tok)
                    threading.Thread(target=self._seed_nfo_tokens_bg, args=([n_opt_tok],), daemon=True).start()

                nifty_index_payload = {
                    "symbol": "NIFTY 50",
                    "ltp": nifty_q["ltp"],
                    "change": nifty_q["change"],
                    "pct": nifty_q["pct"],
                    "timeframe": n_tf,
                    "candle_type": n_ct,
                    "chart": nifty_enriched,
                    "signals": nifty_sigs,
                }
                nifty_oc = self._build_4col_option_chain("NIFTY", nifty_q["ltp"], active_opt_type=n_opt_type)

        # Fetch Nifty ATM Option candles OUTSIDE self._lock so WS ticks keep flowing
        nifty_atm_option_payload = None
        if need_t1:
            nifty_opt_candles = self._get_candles("NFO", n_opt_tok, no_tf, n_opt_q.get("ltp", 0.0)) if n_opt_tok else []
            with self._lock:
                n_opt_q = dict(self.quotes.get(n_opt_tok, n_opt_q)) if n_opt_tok else n_opt_q
                no_inds = list(nifty_opt_indicators) if nifty_opt_indicators is not None else ["ema9", "volume"]
                nifty_opt_enriched = (
                    self._enrich_cached(f"NFO:{n_opt_tok}:{no_tf}", nifty_opt_candles, no_ct, no_inds)
                    if (n_opt_tok and nifty_opt_candles)
                    else {"candles": [], "volume": [], "latest": {}}
                )
                n_contract_label = (
                    f"NIFTY {int(n_opt_atm) if n_opt_atm == int(n_opt_atm) else n_opt_atm:,} {n_opt_type}"
                    if n_opt_atm is not None else "No Data"
                )
                nifty_atm_option_payload = {
                    "has_data": bool(n_opt_tok and nifty_opt_candles),
                    "symbol": "NIFTY",
                    "contract_name": n_contract_label,
                    "expiry": self.expiry_by_name.get("NIFTY", "--"),
                    "option_type": n_opt_type,
                    "signal_side": n_opt_side,
                    "signal_source": n_opt_source,
                    "strike": n_opt_atm or 0,
                    "ltp": n_opt_q.get("ltp", 0.0),
                    "change": n_opt_q.get("change", 0.0),
                    "pct": n_opt_q.get("pct", 0.0),
                    "timeframe": no_tf,
                    "candle_type": no_ct,
                    "chart": nifty_opt_enriched,
                }

        with self._lock:
            if term_norm == "1":
                return {
                    "timestamp": int(time.time()),
                    "mode": "live",
                    "mode_label": "ANGEL ONE SMARTAPI LIVE",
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

            eq_q = dict(self.quotes.get(eq_tok, eq_q))
            atm_opt_q = dict(self.quotes.get(atm_opt_tok, atm_opt_q)) if has_fno else {"ltp": 0.0, "pct": 0.0}
            spot_inds = spot_indicators if spot_indicators is not None else ["ema9", "volume", "rsi14"]
            spot_enriched = self._enrich_cached(f"NSE:{eq_tok}:{s_tf}", spot_candles, s_ct, spot_inds)

            if win == "waiting_919":
                active_strategy = {"matched": False, "side": side_norm, "waiting_919": True, "reason": "Starts at 09:19 IST"}
            elif win == "live_919" and self._baseline_date_iso == today_iso and symbol in self._prev_day_baselines:
                live_bar = self._build_live_915_bar(eq_tok, now_ist)
                if live_bar:
                    active_strategy = evaluate_915_from_live_bar(self._prev_day_baselines[symbol], live_bar, side_norm)
                    self._strategy_cache[(symbol, scan_tf, side_norm)] = (time.time(), active_strategy)
                else:
                    active_strategy = evaluate_915_strategy(spot_candles, side_norm)
                    self._strategy_cache[(symbol, s_tf, side_norm)] = (time.time(), active_strategy)
            else:
                if s_tf == "5m" and spot_candles:
                    strat_g = evaluate_915_strategy(spot_candles, "gainer")
                    strat_l = evaluate_915_strategy(spot_candles, "loser")
                    now_s = time.time()
                    self._strategy_cache[(symbol, "5m", "gainer")] = (now_s, strat_g)
                    self._strategy_cache[(symbol, "5m", "loser")] = (now_s, strat_l)
                    if strat_g.get("first_date") or strat_l.get("first_date"):
                        self._strategy_dirty_count += 1
                    active_strategy = strat_l if side_norm == "loser" else strat_g
                else:
                    cached_5m = self._strategy_cache.get((symbol, "5m", side_norm))
                    active_strategy = cached_5m[1] if cached_5m else evaluate_915_strategy(spot_candles, side_norm)

            gainer_rows = self._attach_strategy_flags(gainers, "gainer", scan_tf)
            loser_rows = self._attach_strategy_flags(losers, "loser", scan_tf)
            # Queue ATM Option candle prefetch for ★/★★ matched rows + Top 15 visible rows so hover opens instantly
            active_attached = loser_rows if side_norm == "loser" else gainer_rows
            pref_targets: List[Tuple[str, str, str]] = []
            seen_pref: set[str] = set()
            pref_opt_type = "PE" if side_norm == "loser" else "CE"
            for r_pref in active_attached:
                is_top = int(r_pref.get("rank", 999)) <= 15
                is_st = int(r_pref.get("stars", 0) or 0) >= 1
                if not (is_top or is_st):
                    continue
                p_sym = r_pref["symbol"]
                if p_sym in seen_pref:
                    continue
                p_atm, _, _ = self._get_atm_and_otm_strikes(p_sym, float(r_pref.get("ltp", 0) or 0))
                if p_atm is None:
                    continue
                p_row = self.nfo_options.get((p_sym, p_atm, pref_opt_type), {})
                p_tok = str(p_row.get("token", ""))
                if p_tok:
                    seen_pref.add(p_sym)
                    pref_targets.append(("NFO", p_tok, o_tf))
            self._option_prefetch_targets = pref_targets
            scanned_cnt = sum(
                1 for x in gainers
                if (x["symbol"], scan_tf, side_norm) in self._strategy_cache
            )
            scan_progress = {"scanned": scanned_cnt, "total": len(gainers)}

            opt_inds = opt_indicators if opt_indicators is not None else ["volume"]
            if has_fno:
                atm_opt_enriched = self._enrich_cached(
                    f"NFO:{atm_opt_tok}:{o_tf}",
                    atm_opt_candles,
                    o_ct,
                    opt_inds,
                )
            else:
                atm_opt_enriched = {"candles": [], "volume": [], "latest": {}}

            stock_oc = self._build_4col_option_chain(symbol, eq_q["ltp"], active_opt_type=opt_type)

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

            atm_display = atm if (has_fno and atm is not None) else 0
            contract_label = (
                f"{symbol} {int(atm_display) if atm_display == int(atm_display) else atm_display:,} {opt_type}"
                if has_fno else "No Data"
            )
            payload = {
                "timestamp": int(time.time()),
                "mode": "live",
                "mode_label": "ANGEL ONE SMARTAPI LIVE",
                "terminal": term_norm,
                "indices_header": idx_hdr,
                "available_indices": INDEX_ORDER,
                "available_indices_meta": INDEX_META,
                "selected_index": idx,
                "selected_side": side_norm,
                "selected_symbol": symbol,
                "gainers": gainer_rows,
                "losers": loser_rows,
                "scan_progress": scan_progress,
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
                    "has_data": has_fno,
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
            }
            if need_t1:
                payload["nifty_index"] = nifty_index_payload
                payload["nifty_atm_option"] = nifty_atm_option_payload
                payload["nifty_option_chain"] = nifty_oc
            return payload

    def get_paper_feed(self) -> Dict:
        """Pure-RAM read-only feed for Paper Trading Auto-Bot (ZERO REST or broker calls)."""
        now_ist = datetime.now(IST)
        today_iso = now_ist.date().isoformat()
        holiday_today = is_nse_holiday(now_ist)
        market_open = _is_nse_market_open(now_ist)
        feed_age_sec = round((time.time() - self._last_ws_data_ts), 1) if self._last_ws_data_ts > 0 else 9999.0
        feed_stale = bool(market_open and self._last_ws_data_ts > 0 and feed_age_sec > 15.0)
        stock_ltps: Dict[str, float] = {}
        stock_options: Dict[str, Dict] = {}
        nifty_options: Dict[str, Dict] = {}
        nifty_ltp = 0.0
        nifty_signal = None
        stock_matches_map: Dict[str, Dict] = {}

        with self._lock:
            n_tok = INDEX_TOKENS["NIFTY 50"]["token"]
            nifty_ltp = float(self.quotes.get(n_tok, {}).get("ltp") or 0.0)

            for sym, tok in self.eq_tokens.items():
                ltp = float(self.quotes.get(tok, {}).get("ltp") or 0.0)
                if ltp > 0:
                    stock_ltps[sym] = ltp

            # Index live option quotes by expiry-tagged contract name (prevents weekly rollover mismatch!)
            for tok, (name, strike, opt_type) in self.token_to_opt.items():
                q_ltp = float(self.quotes.get(tok, {}).get("ltp") or 0.0)
                if q_ltp <= 0:
                    continue
                c_name = self._format_opt_contract_name(name, strike, opt_type)
                ls = int(self.lotsize_by_name.get(name, 65 if name == "NIFTY" else 1) or 1)
                stock_options[f"CONTRACT:{c_name}"] = {
                    "contract_name": c_name,
                    "strike": float(strike),
                    "option_type": opt_type,
                    "ltp": q_ltp,
                    "lot_size": ls,
                }

            # Nifty ATM CE / PE
            if nifty_ltp > 0 and "NIFTY" in self.strikes_by_name:
                n_atm, _nc, _np = self._get_atm_and_otm_strikes("NIFTY", nifty_ltp)
                if n_atm is not None:
                    n_ls = int(self.lotsize_by_name.get("NIFTY", 65) or 65)
                    for ot in ("CE", "PE"):
                        meta = self.nfo_options.get(("NIFTY", n_atm, ot))
                        if meta:
                            o_ltp = float(self.quotes.get(meta["token"], {}).get("ltp") or 0.0)
                            if o_ltp > 0:
                                c_name = self._format_opt_contract_name("NIFTY", n_atm, ot)
                                nifty_options[ot] = {
                                    "contract_name": c_name,
                                    "strike": float(n_atm),
                                    "option_type": ot,
                                    "ltp": o_ltp,
                                    "lot_size": n_ls,
                                }

            # Nifty bot signals strictly from isolated slots (5m 9EMA+Vol+RSI and 15m PDH/PDL)
            nifty_5m_signal = dict(self._bot_nifty_5m_sig) if isinstance(self._bot_nifty_5m_sig, dict) else None
            nifty_pdh_signal = dict(self._bot_nifty_pdh_sig) if isinstance(self._bot_nifty_pdh_sig, dict) else None
            nifty_signal = nifty_5m_signal

            # Strategy ★ / ★★ matches from RAM cache for today (strict ISO date comparison)
            for (sym, _tf, side_k), (_ts, strat) in self._strategy_cache.items():
                if not isinstance(strat, dict) or not strat.get("matched"):
                    continue
                f_iso = str(strat.get("first_date_iso") or "")
                if not f_iso and strat.get("first_time"):
                    try:
                        f_iso = datetime.fromtimestamp(int(strat["first_time"]), tz=IST).date().isoformat()
                    except Exception:
                        f_iso = ""
                if f_iso != today_iso:
                    continue
                ltp_s = stock_ltps.get(sym, 0.0)
                if ltp_s <= 0:
                    continue
                side_eval = str(strat.get("side") or side_k or "gainer")
                oi_ok = self._eval_stock_otm3_oi(sym, ltp_s, side_eval)[0]
                stars = 2 if oi_ok else 1
                prev = stock_matches_map.get(sym)
                if prev is None or stars > int(prev.get("stars") or 0):
                    stock_matches_map[sym] = {
                        "symbol": sym,
                        "side": side_eval,
                        "stars": stars,
                        "ltp": ltp_s,
                    }

            # Resolve ATM option quotes for matched stocks (+ auto-seed/subscribe for unattended Option-mode bot)
            atm_seed: List[str] = []
            atm_sub: List[str] = []
            for sym, m in stock_matches_map.items():
                if sym not in self.strikes_by_name:
                    continue
                atm_s, _ce, _pe = self._get_atm_and_otm_strikes(sym, m["ltp"])
                if atm_s is None:
                    continue
                s_lbl = int(atm_s) if float(atm_s).is_integer() else atm_s
                ls = int(self.lotsize_by_name.get(sym, 1) or 1)
                for ot in ("CE", "PE"):
                    meta = self.nfo_options.get((sym, atm_s, ot))
                    if not meta:
                        continue
                    tok = str(meta.get("token") or "")
                    if tok:
                        if tok not in self._seeded_nfo_tokens and tok not in self._seeding_in_flight:
                            atm_seed.append(tok)
                        if tok not in self._subscribed_tokens:
                            atm_sub.append(tok)
                    o_ltp = float(self.quotes.get(tok, {}).get("ltp") or 0.0)
                    if o_ltp > 0:
                        c_name = f"{sym} {s_lbl} {ot}"
                        stock_options[f"{sym}:{ot}"] = {
                            "contract_name": c_name,
                            "strike": float(atm_s),
                            "option_type": ot,
                            "ltp": o_ltp,
                            "lot_size": ls,
                        }
            if atm_seed or atm_sub:
                self._ensure_nfo_tokens_seeded_and_subscribed(atm_seed, atm_sub)

        return {
            "mode": "live",
            "market_open": market_open,
            "is_holiday": holiday_today,
            "feed_stale": feed_stale,
            "feed_age_sec": feed_age_sec,
            "nifty_ltp": nifty_ltp,
            "nifty_options": nifty_options,
            "nifty_signal": nifty_signal,
            "nifty_5m_signal": nifty_5m_signal,
            "nifty_pdh_signal": nifty_pdh_signal,
            "stock_ltps": stock_ltps,
            "stock_options": stock_options,
            "stock_matches": list(stock_matches_map.values()),
        }
