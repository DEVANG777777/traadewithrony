"""FastAPI server providing static UI, REST settings/snapshot, and 1-second WebSocket stream."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.websockets import WebSocketState

from app.config import BASE_DIR, get_settings, has_smartapi_credentials, is_cross_site_mutation, is_remote_or_proxied, save_settings_to_env
from app.engine import engine
from app.paper_engine import get_paper_engine

logger = logging.getLogger("tradewithrony.main")
_last_ticker_err_ts: float = 0.0
_last_live_retry_ts: float = 0.0

STATIC_DIR = BASE_DIR / "static"
security = HTTPBasic(auto_error=False)


def _check_basic_auth(
    request: Request,
    credentials: HTTPBasicCredentials | None = Depends(security),
) -> None:
    cfg = get_settings()
    u = cfg.get("APP_AUTH_USER", "")
    p = cfg.get("APP_AUTH_PASS", "")
    if not u or not p:
        client_host = request.client.host if request.client else ""
        if is_remote_or_proxied(request.headers, client_host):
            logger.warning("Blocked remote/proxied request because APP_AUTH_USER/PASS are not set (host=%s)", request.headers.get("host", ""))
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="APP_AUTH_USER and APP_AUTH_PASS must be set in .env before exposing this app behind a domain or proxy.",
            )
        return
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Basic"},
        )
    ok_u = secrets.compare_digest(credentials.username.encode("utf-8"), u.encode("utf-8"))
    ok_p = secrets.compare_digest(credentials.password.encode("utf-8"), p.encode("utf-8"))
    if not (ok_u and ok_p):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )


def _verify_ws_auth(ws: WebSocket) -> bool:
    cfg = get_settings()
    u = cfg.get("APP_AUTH_USER", "")
    p = cfg.get("APP_AUTH_PASS", "")
    if not u or not p:
        client_host = ws.client.host if ws.client else ""
        if is_remote_or_proxied(ws.headers, client_host):
            logger.warning("Blocked remote/proxied WebSocket because APP_AUTH_USER/PASS are not set (host=%s)", ws.headers.get("host", ""))
            return False
        return True
    auth = ws.headers.get("authorization", "")
    if not auth.lower().startswith("basic "):
        return False
    try:
        decoded = base64.b64decode(auth.split(" ", 1)[1]).decode("utf-8")
        user, pwd = decoded.split(":", 1)
        return secrets.compare_digest(user, u) and secrets.compare_digest(pwd, p)
    except Exception:
        return False


async def _market_ticker_loop() -> None:
    """Tick the market engine and Paper Trading Auto-Bot every 1.0 second cleanly."""
    global _last_ticker_err_ts, _last_live_retry_ts
    while True:
        try:
            # If boot happened before Wi-Fi/DNS connected, auto-retry Angel One live login every 30s
            now_t = time.time()
            if (
                engine.active_mode == "simulation"
                and (now_t - _last_live_retry_ts) >= 30.0
                and has_smartapi_credentials()
            ):
                _last_live_retry_ts = now_t
                logger.info("Retrying Angel One SmartAPI live login after boot/network fallback...")
                await asyncio.to_thread(engine.initialize_mode)

            engine.tick()
            feed = await asyncio.to_thread(engine.get_paper_feed)
            pe = get_paper_engine(str(feed.get("mode", engine.active_mode)))
            await asyncio.to_thread(pe.step, feed)
            if engine.active_mode == "live" and hasattr(engine.live_client, "set_pinned_option_contracts"):
                open_contracts = await asyncio.to_thread(pe.get_open_contract_names)
                engine.live_client.set_pinned_option_contracts(open_contracts)
        except Exception:
            now_t = time.time()
            if now_t - _last_ticker_err_ts >= 30.0:
                _last_ticker_err_ts = now_t
                logger.exception("Market ticker / paper step error")
        await asyncio.sleep(1.0)


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = get_settings()
    if cfg.get("APP_HOST", "127.0.0.1") not in ("127.0.0.1", "localhost") and not (
        cfg.get("APP_AUTH_USER") and cfg.get("APP_AUTH_PASS")
    ):
        logger.warning(
            "SECURITY WARNING: APP_HOST=%s without APP_AUTH_USER/APP_AUTH_PASS configured!",
            cfg.get("APP_HOST"),
        )
    task = asyncio.create_task(_market_ticker_loop())
    try:
        yield
    finally:
        task.cancel()
        engine.live_client.stop()


app = FastAPI(title="TradeWithRony - Angel One SmartAPI Terminal", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1024)


@app.middleware("http")
async def _static_cache_headers(request: Request, call_next):
    if is_cross_site_mutation(request.method, request.url.path, request.headers):
        logger.warning(
            "Blocked cross-site API mutation %s %s (origin=%s, sec-fetch-site=%s)",
            request.method, request.url.path,
            request.headers.get("origin", ""), request.headers.get("sec-fetch-site", ""),
        )
        return Response(
            content='{"detail":"Cross-site request blocked"}',
            status_code=403,
            media_type="application/json",
        )
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/static/vendor/"):
        response.headers.setdefault("Cache-Control", "public, max-age=604800")
    elif path.startswith("/static/"):
        # Always revalidate app CSS/JS so Desktop App gets updates immediately without manual Ctrl+Shift+R
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    elif path == "/":
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class SettingsPayload(BaseModel):
    APP_MODE: str = "auto"
    ANGEL_API_KEY: str = ""
    ANGEL_CLIENT_CODE: str = ""
    ANGEL_PIN: str = ""
    ANGEL_TOTP_SECRET: str = ""


@app.get("/", dependencies=[Depends(_check_basic_auth)])
async def serve_index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> Response:
    return Response(status_code=204)


@app.get("/api/health", dependencies=[Depends(_check_basic_auth)])
async def health() -> Dict:
    return {
        "ok": True,
        "mode": engine.active_mode,
        "status_message": engine.status_message,
    }


@app.get("/api/snapshot", dependencies=[Depends(_check_basic_auth)])
async def get_snapshot(
    index: str = "NIFTY F&O",
    symbol: str = "RELIANCE",
    side: str = "gainer",
    spot_tf: str = "5m",
    opt_tf: str = "5m",
    spot_ct: str = "candles",
    opt_ct: str = "candles",
    spot_ind: str = "ema9,volume,rsi14",
    opt_ind: str = "volume",
    terminal: str = "all",
    nifty_tf: str = "1m",
    nifty_ct: str = "candles",
    nifty_ind: str = "ema9,volume",
    nifty_opt_tf: str = "1m",
    nifty_opt_ct: str = "candles",
    nifty_opt_ind: str = "ema9,volume",
    nifty_view_dir: str = "auto",
    nifty_view_target: float = 0.0,
) -> Dict:
    snap = await asyncio.to_thread(
        engine.get_snapshot,
        index_name=index,
        symbol=symbol,
        side=side,
        spot_tf=spot_tf,
        opt_tf=opt_tf,
        spot_candle_type=spot_ct,
        opt_candle_type=opt_ct,
        spot_indicators=[x.strip() for x in spot_ind.split(",") if x.strip()],
        opt_indicators=[x.strip() for x in opt_ind.split(",") if x.strip()],
        terminal=terminal,
        nifty_tf=nifty_tf,
        nifty_candle_type=nifty_ct,
        nifty_indicators=[x.strip() for x in nifty_ind.split(",") if x.strip()],
        nifty_opt_tf=nifty_opt_tf,
        nifty_opt_candle_type=nifty_opt_ct,
        nifty_opt_indicators=[x.strip() for x in nifty_opt_ind.split(",") if x.strip()],
        nifty_view_dir=nifty_view_dir,
        nifty_view_target=nifty_view_target,
    )
    for chart_section in ("nifty_index", "nifty_atm_option", "stock_spot", "stock_atm_option"):
        sec = snap.get(chart_section)
        if sec and sec.get("chart"):
            sec["chart"] = _cap_chart_bars(sec["chart"], 500)
    return snap


class PaperAccountSettingsPayload(BaseModel):
    enabled: bool | None = None
    trade_mode: str | None = None
    per_trade_capital: float | None = None
    option_lots: int | None = None
    sl_pct: float | None = None
    target_pct: float | None = None
    spot_sl_pct: float | None = None
    spot_target_pct: float | None = None
    max_open_trades: int | None = None
    daily_loss_limit: float | None = None
    entry_cutoff_time: str | None = None
    auto_square_off_time: str | None = None
    include_charges: bool | None = None
    slippage_pct: float | None = None
    trailing_sl: bool | None = None


class PaperResetPayload(BaseModel):
    starting_capital: float | None = None


class PaperSquareOffPayload(BaseModel):
    account_id: str | None = None


def _active_paper_engine(mode: str | None = None):
    if mode in ("live", "simulation"):
        return get_paper_engine(mode)
    return get_paper_engine(engine.active_mode)


@app.get("/api/paper/state", dependencies=[Depends(_check_basic_auth)])
async def paper_state(mode: str | None = None) -> Dict:
    feed = await asyncio.to_thread(engine.get_paper_feed)
    pe = _active_paper_engine(mode)
    meta = {
        "mode": feed.get("mode", engine.active_mode),
        "market_open": bool(feed.get("market_open", False)),
        "is_holiday": bool(feed.get("is_holiday", False)),
        "feed_stale": bool(feed.get("feed_stale", False)),
        "feed_age_sec": float(feed.get("feed_age_sec", 0.0) or 0.0),
        "nifty_ltp": float(feed.get("nifty_ltp") or 0.0),
        "stock_match_count": len(feed.get("stock_matches") or []),
        "dstar_match_count": sum(1 for m in (feed.get("stock_matches") or []) if int(m.get("stars") or 0) >= 2),
        "has_nifty_signal": bool(feed.get("nifty_signal")),
    }
    return await asyncio.to_thread(pe.get_state, meta)


@app.post("/api/paper/account/{account_id}/settings", dependencies=[Depends(_check_basic_auth)])
async def paper_update_account(account_id: str, payload: PaperAccountSettingsPayload, mode: str | None = None) -> Dict:
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    pe = _active_paper_engine(mode)
    try:
        return await asyncio.to_thread(pe.update_account_settings, account_id, updates)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/paper/account/{account_id}/reset", dependencies=[Depends(_check_basic_auth)])
async def paper_reset_account(account_id: str, payload: PaperResetPayload | None = None, mode: str | None = None) -> Dict:
    cap = payload.starting_capital if payload else None
    pe = _active_paper_engine(mode)
    try:
        return await asyncio.to_thread(pe.reset_account, account_id, cap)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/paper/position/{pos_id}/exit", dependencies=[Depends(_check_basic_auth)])
async def paper_exit_position(pos_id: int, mode: str | None = None) -> Dict:
    pe = _active_paper_engine(mode)
    try:
        return await asyncio.to_thread(pe.exit_position, pos_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/paper/square-off-all", dependencies=[Depends(_check_basic_auth)])
async def paper_square_off_all(payload: PaperSquareOffPayload | None = None, mode: str | None = None) -> Dict:
    acc_id = payload.account_id if payload else None
    pe = _active_paper_engine(mode)
    return await asyncio.to_thread(pe.square_off_all, acc_id)


@app.get("/api/paper/account/{account_id}/csv", dependencies=[Depends(_check_basic_auth)])
async def paper_export_csv(account_id: str, mode: str | None = None) -> Response:
    pe = _active_paper_engine(mode)
    csv_text = await asyncio.to_thread(pe.export_csv, account_id)
    safe_name = "".join(c for c in account_id if c.isalnum() or c in ("_", "-")) or "all"
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="paper_trades_{pe.db_mode}_{safe_name}.csv"'},
    )


@app.get("/api/settings", dependencies=[Depends(_check_basic_auth)])
async def read_settings() -> Dict:
    cfg = get_settings()
    return {
        "APP_MODE": cfg["APP_MODE"],
        "ANGEL_API_KEY": ("***" + cfg["ANGEL_API_KEY"][-4:]) if len(cfg["ANGEL_API_KEY"]) > 4 else cfg["ANGEL_API_KEY"],
        "ANGEL_CLIENT_CODE": cfg["ANGEL_CLIENT_CODE"],
        "HAS_PIN": bool(cfg["ANGEL_PIN"]),
        "HAS_TOTP": bool(cfg["ANGEL_TOTP_SECRET"]),
        "active_mode": engine.active_mode,
        "status_message": engine.status_message,
    }


@app.post("/api/settings", dependencies=[Depends(_check_basic_auth)])
async def update_settings(payload: SettingsPayload) -> Dict:
    updates: Dict[str, str] = {"APP_MODE": payload.APP_MODE}
    if payload.ANGEL_API_KEY and not payload.ANGEL_API_KEY.startswith("***"):
        updates["ANGEL_API_KEY"] = payload.ANGEL_API_KEY
    if payload.ANGEL_CLIENT_CODE:
        updates["ANGEL_CLIENT_CODE"] = payload.ANGEL_CLIENT_CODE
    if payload.ANGEL_PIN:
        updates["ANGEL_PIN"] = payload.ANGEL_PIN
    if payload.ANGEL_TOTP_SECRET:
        updates["ANGEL_TOTP_SECRET"] = payload.ANGEL_TOTP_SECRET

    save_settings_to_env(updates)
    mode, msg = await asyncio.to_thread(engine.initialize_mode)
    return {"ok": True, "active_mode": mode, "status_message": msg}


_CHART_SERIES_KEYS = (
    "candles", "volume", "ema9", "ema20", "ema50",
    "vwap", "supertrend", "bb_upper", "bb_mid", "bb_lower", "rsi14",
)


def _cap_chart_bars(chart_dict: Dict, max_bars: int = 500) -> Dict:
    """Shallow-slice initial chart series to trailing max_bars for instant browser load."""
    out: Dict = {"latest": chart_dict.get("latest", {})}
    if "is_delta" in chart_dict:
        out["is_delta"] = chart_dict["is_delta"]
    for k in _CHART_SERIES_KEYS:
        arr = chart_dict.get(k) or []
        out[k] = arr[-max_bars:] if len(arr) > max_bars else arr
    return out


def _trim_chart_delta(chart_dict: Dict) -> Dict:
    """Keep only trailing 3 bars for lightweight 1s WebSocket ticks when full history was already sent."""
    out: Dict = {"is_delta": True, "latest": chart_dict.get("latest", {})}
    for k in _CHART_SERIES_KEYS:
        arr = chart_dict.get(k) or []
        out[k] = arr[-3:] if len(arr) > 3 else arr
    return out


def _list_star_meta(rows: list) -> Dict[str, int]:
    d_cnt = 0
    s_cnt = 0
    for r in rows:
        stars = int(r.get("stars", 1 if r.get("star") else 0) or 0)
        if stars >= 2:
            d_cnt += 1
        elif stars == 1:
            s_cnt += 1
    return {"total": len(rows), "double_stars": d_cnt, "single_stars": s_cnt}


@app.websocket("/ws/live")
async def websocket_live(ws: WebSocket) -> None:
    if not _verify_ws_auth(ws):
        await ws.close(code=1008)
        return
    await ws.accept()
    qp = ws.query_params
    def _qp_list(key: str, default: list[str]) -> list[str]:
        raw = qp.get(key)
        if raw is None:
            return list(default)
        return [x.strip() for x in raw.split(",") if x.strip()]

    term_init = qp.get("terminal", "1")
    if term_init not in ("1", "2", "3", "all"):
        term_init = "1"
    try:
        view_tgt_init = max(0.0, float(qp.get("nifty_view_target", "0") or 0.0))
    except (TypeError, ValueError):
        view_tgt_init = 0.0

    state: Dict = {
        "index": qp.get("index", "NIFTY F&O"),
        "symbol": qp.get("symbol", ""),
        "side": "loser" if qp.get("side") == "loser" else "gainer",
        "spot_tf": qp.get("spot_tf", "5m"),
        "opt_tf": qp.get("opt_tf", "5m"),
        "spot_candle_type": qp.get("spot_ct", "candles"),
        "opt_candle_type": qp.get("opt_ct", "candles"),
        "spot_indicators": _qp_list("spot_ind", ["ema9", "volume", "rsi14"]),
        "opt_indicators": _qp_list("opt_ind", ["volume"]),
        "terminal": term_init,
        "nifty_tf": qp.get("nifty_tf", "1m"),
        "nifty_candle_type": qp.get("nifty_ct", "candles"),
        "nifty_indicators": _qp_list("nifty_ind", ["ema9", "volume"]),
        "nifty_opt_tf": qp.get("nifty_opt_tf", "1m"),
        "nifty_opt_candle_type": qp.get("nifty_opt_ct", "candles"),
        "nifty_opt_indicators": _qp_list("nifty_opt_ind", ["ema9", "volume"]),
        "nifty_view_dir": qp.get("nifty_view_dir", "auto"),
        "nifty_view_target": view_tgt_init,
        "req_seq": 0,
    }
    sent_keys = {"spot": "", "opt": "", "nifty": "", "nifty_opt": "", "nifty_sig": "", "t2_lists": "", "meta": ""}
    sent_strat_sigs: Dict[str, str] = {}
    send_lock = asyncio.Lock()

    def _build_snap(allow_delta: bool = True) -> Dict:
        snap = dict(engine.get_snapshot(
            index_name=state["index"],
            symbol=state["symbol"],
            side=state["side"],
            spot_tf=state["spot_tf"],
            opt_tf=state["opt_tf"],
            spot_candle_type=state["spot_candle_type"],
            opt_candle_type=state["opt_candle_type"],
            spot_indicators=state["spot_indicators"],
            opt_indicators=state["opt_indicators"],
            terminal=state["terminal"],
            nifty_tf=state["nifty_tf"],
            nifty_candle_type=state["nifty_candle_type"],
            nifty_indicators=state["nifty_indicators"],
            nifty_opt_tf=state["nifty_opt_tf"],
            nifty_opt_candle_type=state["nifty_opt_candle_type"],
            nifty_opt_indicators=state["nifty_opt_indicators"],
            nifty_view_dir=state["nifty_view_dir"],
            nifty_view_target=state["nifty_view_target"],
        ))

        if allow_delta and sent_keys["meta"] == "1":
            snap.pop("available_indices", None)
            snap.pop("available_indices_meta", None)
        else:
            sent_keys["meta"] = "1"

        nf = snap.get("nifty_index")
        if nf and nf.get("chart"):
            nf = dict(nf)
            snap["nifty_index"] = nf
            nf_c = nf["chart"].get("candles") or []
            nf_head = int(nf_c[0]["time"]) if nf_c else 0
            nf_hist = 1 if len(nf_c) > 5 else 0
            n_key = f"{snap.get('mode')}|{nf['symbol']}|{nf['timeframe']}|{nf['candle_type']}|{','.join(state['nifty_indicators'])}|{nf_head}|{nf_hist}"
            if allow_delta and sent_keys["nifty"] == n_key:
                nf["chart"] = _trim_chart_delta(nf["chart"])
            else:
                nf["chart"] = _cap_chart_bars(nf["chart"], 500)
                sent_keys["nifty"] = n_key
            sig_obj = nf.get("signals")
            if sig_obj:
                sig_key = f"{snap.get('mode')}|{nf['timeframe']}|{sig_obj.get('sig', '')}"
                if allow_delta and sent_keys["nifty_sig"] == sig_key:
                    nf.pop("signals", None)
                    nf["signals_unchanged"] = True
                else:
                    sent_keys["nifty_sig"] = sig_key

        n_op = snap.get("nifty_atm_option")
        if n_op:
            n_op = dict(n_op)
            snap["nifty_atm_option"] = n_op
            if not n_op.get("has_data", True):
                sent_keys["nifty_opt"] = f"{snap.get('mode')}|NIFTY|NO_DATA"
            elif n_op.get("chart"):
                no_c = n_op["chart"].get("candles") or []
                no_head = int(no_c[0]["time"]) if no_c else 0
                no_hist = 1 if len(no_c) > 5 else 0
                no_key = f"{snap.get('mode')}|NIFTY|{n_op.get('strike')}|{n_op.get('option_type')}|{n_op['timeframe']}|{n_op['candle_type']}|{','.join(state['nifty_opt_indicators'])}|{no_head}|{no_hist}"
                if allow_delta and sent_keys["nifty_opt"] == no_key:
                    n_op["chart"] = _trim_chart_delta(n_op["chart"])
                else:
                    n_op["chart"] = _cap_chart_bars(n_op["chart"], 500)
                    sent_keys["nifty_opt"] = no_key

        sp = snap.get("stock_spot")
        if sp and sp.get("chart"):
            sp = dict(sp)
            snap["stock_spot"] = sp
            sp_c = sp["chart"].get("candles") or []
            sp_head = int(sp_c[0]["time"]) if sp_c else 0
            sp_hist = 1 if len(sp_c) > 5 else 0
            s_key = f"{snap.get('mode')}|{sp['symbol']}|{sp['timeframe']}|{sp['candle_type']}|{','.join(state['spot_indicators'])}|{sp_head}|{sp_hist}"
            if allow_delta and sent_keys["spot"] == s_key:
                sp["chart"] = _trim_chart_delta(sp["chart"])
            else:
                sp["chart"] = _cap_chart_bars(sp["chart"], 500)
                sent_keys["spot"] = s_key

        op = snap.get("stock_atm_option")
        if op:
            op = dict(op)
            snap["stock_atm_option"] = op
            if not op.get("has_data", True):
                sent_keys["opt"] = f"{snap.get('mode')}|{op.get('symbol')}|NO_DATA"
            elif op.get("chart"):
                op_c = op["chart"].get("candles") or []
                op_head = int(op_c[0]["time"]) if op_c else 0
                op_hist = 1 if len(op_c) > 5 else 0
                o_key = f"{snap.get('mode')}|{op['symbol']}|{op['option_type']}|{op['timeframe']}|{op['candle_type']}|{','.join(state['opt_indicators'])}|{op_head}|{op_hist}"
                if allow_delta and sent_keys["opt"] == o_key:
                    op["chart"] = _trim_chart_delta(op["chart"])
                else:
                    op["chart"] = _cap_chart_bars(op["chart"], 500)
                    sent_keys["opt"] = o_key

        if isinstance(snap.get("gainers"), list) and isinstance(snap.get("losers"), list):
            g_all = snap["gainers"]
            l_all = snap["losers"]
            snap["gainers_meta"] = _list_star_meta(g_all)
            snap["losers_meta"] = _list_star_meta(l_all)
            active_side = "loser" if snap.get("selected_side") == "loser" else "gainer"
            active_rows = l_all if active_side == "loser" else g_all

            list_sig = repr((
                snap.get("selected_index"),
                snap.get("selected_symbol"),
                active_side,
                snap.get("scan_progress"),
                snap["gainers_meta"],
                snap["losers_meta"],
                [(r["symbol"], r["ltp"], r["pct"], r.get("stars", 0)) for r in active_rows],
            ))
            # Always drop inactive tab array (tab counts remain live via *_meta)
            snap.pop("gainers", None)
            snap.pop("losers", None)
            if allow_delta and sent_keys["t2_lists"] == list_sig:
                snap["lists_unchanged"] = True
            else:
                sent_keys["t2_lists"] = list_sig
                slim_rows = []
                for r in active_rows:
                    st_obj = r.get("strategy")
                    sym_k = f"{active_side}|{r['symbol']}"
                    st_sig = repr((
                        r.get("stars", 0),
                        (st_obj or {}).get("first_date"),
                        (st_obj or {}).get("oi_confirmed"),
                        (st_obj or {}).get("waiting_919"),
                        (st_obj or {}).get("call_otm3_oi_sum"),
                        (st_obj or {}).get("put_otm3_oi_sum"),
                    )) if st_obj else ""
                    if st_obj and sent_strat_sigs.get(sym_k) != st_sig:
                        sent_strat_sigs[sym_k] = st_sig
                        slim_rows.append(r)
                    else:
                        slim_rows.append({k: v for k, v in r.items() if k != "strategy"})
                snap["active_side_rows"] = slim_rows
        return snap

    async def _safe_send(allow_delta: bool = True) -> bool:
        try:
            async with send_lock:
                if ws.client_state != WebSocketState.CONNECTED:
                    return False
                seq = int(state["req_seq"])
                snap = await asyncio.to_thread(_build_snap, allow_delta)
                snap["seq"] = seq
                if ws.client_state != WebSocketState.CONNECTED:
                    return False
                await ws.send_text(json.dumps(snap, separators=(",", ":")))
                return True
        except (WebSocketDisconnect, RuntimeError):
            return False

    async def _receiver() -> None:
        try:
            while True:
                msg = await ws.receive_json()
                if isinstance(msg, dict):
                    prev_terminal = state["terminal"]
                    prev_view = (state["nifty_view_dir"], state["nifty_view_target"])
                    for k in ("index", "symbol", "side", "spot_tf", "opt_tf", "spot_candle_type", "opt_candle_type", "terminal", "nifty_tf", "nifty_candle_type", "nifty_opt_tf", "nifty_opt_candle_type", "nifty_view_dir"):
                        if k in msg:
                            state[k] = str(msg[k])
                    if "nifty_view_target" in msg:
                        try:
                            state["nifty_view_target"] = max(0.0, float(msg["nifty_view_target"] or 0.0))
                        except (TypeError, ValueError):
                            state["nifty_view_target"] = 0.0
                    for k in ("spot_indicators", "opt_indicators", "nifty_indicators", "nifty_opt_indicators"):
                        if k in msg and isinstance(msg[k], list):
                            state[k] = [str(x) for x in msg[k]]
                    if "req_seq" in msg:
                        try:
                            state["req_seq"] = max(int(state["req_seq"]), int(msg["req_seq"]))
                        except (TypeError, ValueError):
                            pass
                    if (state["nifty_view_dir"], state["nifty_view_target"]) != prev_view:
                        sent_keys["nifty_sig"] = ""
                        sent_keys["nifty_opt"] = ""
                    if "index" in msg or "side" in msg or "symbol" in msg:
                        sent_keys["t2_lists"] = ""
                    if msg.get("force_full") or state["terminal"] != prev_terminal:
                        sent_keys["spot"] = ""
                        sent_keys["opt"] = ""
                        sent_keys["nifty"] = ""
                        sent_keys["nifty_opt"] = ""
                        sent_keys["nifty_sig"] = ""
                        sent_keys["t2_lists"] = ""
                    if not await _safe_send(True):
                        break
        except (WebSocketDisconnect, RuntimeError):
            pass
        except Exception:
            pass

    recv_task = asyncio.create_task(_receiver())
    loop = asyncio.get_running_loop()
    try:
        while True:
            t0 = loop.time()
            if not await _safe_send(True):
                break
            elapsed = loop.time() - t0
            await asyncio.sleep(max(0.05, 1.0 - elapsed))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        recv_task.cancel()
