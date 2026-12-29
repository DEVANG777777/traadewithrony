"""Isolated Paper Trading (Virtual Money) Auto-Bot Engine with SQLite persistence.

SAFETY GUARANTEE:
- This module NEVER imports SmartConnect or calls any real Angel One order API.
- It only reads in-memory live/simulation quotes & strategy signals passed via `feed`.
- Zero real funds or demat accounts can ever be affected.
"""

from __future__ import annotations

import csv
import io
import math
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.config import DATA_DIR

IST = timezone(timedelta(hours=5, minutes=30))
LIVE_PAPER_DB_PATH = DATA_DIR / "paper_trading_live.db"
SIM_PAPER_DB_PATH = DATA_DIR / "paper_trading_sim.db"
PAPER_DB_PATH = LIVE_PAPER_DB_PATH

DEFAULT_ACCOUNTS: List[Dict[str, Any]] = [
    {
        "account_id": "nifty_signal",
        "label": "Strategy A — T1 Nifty Signal",
        "short_label": "T1 Nifty",
        "description": "9-EMA Cross + Vol (> prev 2) + RSI(14) + 3-OTM OI (1:2 RR)",
        "enabled": 1,
        "trade_mode": "option",  # spot | option | both
        "starting_capital": 100000.0,
        "per_trade_capital": 25000.0,
        "option_lots": 1,
        "sl_pct": 15.0,
        "target_pct": 30.0,
        "spot_sl_pct": 0.35,
        "spot_target_pct": 0.70,
        "max_open_trades": 1,
        "daily_loss_limit": 5000.0,
        "entry_cutoff_time": "15:00",
        "auto_square_off_time": "15:15",
        "include_charges": 1,
        "slippage_pct": 0.10,
        "trailing_sl": 1,
    },
    {
        "account_id": "stock_star",
        "label": "Strategy B — T2 Stock ★",
        "short_label": "Stock ★",
        "description": "9:15 candle Low/High vs 9 EMA + Volume > Prev Day Max Vol",
        "enabled": 1,
        "trade_mode": "spot",  # spot | option | both
        "starting_capital": 100000.0,
        "per_trade_capital": 20000.0,
        "option_lots": 1,
        "sl_pct": 15.0,
        "target_pct": 30.0,
        "spot_sl_pct": 0.50,
        "spot_target_pct": 1.00,
        "max_open_trades": 3,
        "daily_loss_limit": 3000.0,
        "entry_cutoff_time": "10:30",
        "auto_square_off_time": "15:15",
        "include_charges": 1,
        "slippage_pct": 0.10,
        "trailing_sl": 1,
    },
    {
        "account_id": "stock_dstar",
        "label": "Strategy C — T2 Stock ★★",
        "short_label": "Stock ★★",
        "description": "9:15 ★ Strategy + Option Chain 3-OTM OI Confirmation",
        "enabled": 1,
        "trade_mode": "spot",  # spot | option | both
        "starting_capital": 100000.0,
        "per_trade_capital": 20000.0,
        "option_lots": 1,
        "sl_pct": 15.0,
        "target_pct": 30.0,
        "spot_sl_pct": 0.50,
        "spot_target_pct": 1.00,
        "max_open_trades": 3,
        "daily_loss_limit": 3000.0,
        "entry_cutoff_time": "10:30",
        "auto_square_off_time": "15:15",
        "include_charges": 1,
        "slippage_pct": 0.10,
        "trailing_sl": 1,
    },
]

_ACCOUNT_ORDER = [a["account_id"] for a in DEFAULT_ACCOUNTS]


def _now_ist() -> datetime:
    return datetime.now(IST)


def _fmt_ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _parse_hhmm(val: str, fallback: Tuple[int, int] = (15, 15)) -> Tuple[int, int]:
    try:
        parts = str(val or "").strip().split(":")
        h = int(parts[0])
        m = int(parts[1])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return (h, m)
    except Exception:
        pass
    return fallback


def _calc_order_charges(turnover: float, instrument_type: str, include_charges: bool) -> float:
    """Estimate realistic Indian brokerage (₹20/order) + STT/Exch/GST/SEBI per leg."""
    if not include_charges or turnover <= 0:
        return 0.0
    brokerage = 20.0
    tax_rate = 0.0012 if instrument_type == "OPTION" else 0.0006
    return round(brokerage + turnover * tax_rate, 2)


def _apply_slippage(price: float, side: str, slippage_pct: float) -> float:
    """BUY fills slightly higher; SELL fills slightly lower when slippage > 0."""
    p = max(0.05, float(price))
    slip = max(0.0, min(2.0, float(slippage_pct or 0.0))) / 100.0
    if slip <= 0:
        return round(p, 2)
    return round(p * (1.0 + slip if side == "BUY" else 1.0 - slip), 2)


def _calc_unrealized(direction: str, entry_price: float, ltp: float, qty: int) -> float:
    if direction == "SELL":
        return round((entry_price - ltp) * qty, 2)
    return round((ltp - entry_price) * qty, 2)


class PaperTradingEngine:
    """Thread-safe SQLite-backed Auto-Bot Paper Trading Engine."""

    def __init__(self, db_path: Path = PAPER_DB_PATH, db_mode: str = "live") -> None:
        self._lock = threading.RLock()
        self.db_path = Path(db_path)
        self.db_mode = "simulation" if str(db_mode).lower() == "simulation" else "live"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._last_step_ts: float = 0.0
        self._last_stale_log_ts: float = 0.0
        self._skip_logged_keys: set[str] = set()
        self._init_db()

    @contextmanager
    def _conn(self):
        con = sqlite3.connect(str(self.db_path), timeout=10.0)
        con.row_factory = sqlite3.Row
        try:
            yield con
        finally:
            con.close()

    def _init_db(self) -> None:
        with self._lock, self._conn() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS paper_accounts (
                    account_id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    short_label TEXT NOT NULL,
                    description TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    trade_mode TEXT NOT NULL DEFAULT 'spot',
                    starting_capital REAL NOT NULL DEFAULT 100000.0,
                    cash_balance REAL NOT NULL DEFAULT 100000.0,
                    per_trade_capital REAL NOT NULL DEFAULT 20000.0,
                    option_lots INTEGER NOT NULL DEFAULT 1,
                    sl_pct REAL NOT NULL DEFAULT 15.0,
                    target_pct REAL NOT NULL DEFAULT 30.0,
                    spot_sl_pct REAL NOT NULL DEFAULT 0.50,
                    spot_target_pct REAL NOT NULL DEFAULT 1.00,
                    max_open_trades INTEGER NOT NULL DEFAULT 3,
                    daily_loss_limit REAL NOT NULL DEFAULT 3000.0,
                    entry_cutoff_time TEXT NOT NULL DEFAULT '10:30',
                    auto_square_off_time TEXT NOT NULL DEFAULT '15:15',
                    include_charges INTEGER NOT NULL DEFAULT 1,
                    slippage_pct REAL NOT NULL DEFAULT 0.05,
                    trailing_sl INTEGER NOT NULL DEFAULT 0,
                    kill_switched_date TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS paper_positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    instrument_type TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    option_type TEXT NOT NULL DEFAULT '',
                    strike REAL NOT NULL DEFAULT 0.0,
                    lot_size INTEGER NOT NULL DEFAULT 1,
                    lots INTEGER NOT NULL DEFAULT 0,
                    qty INTEGER NOT NULL,
                    entry_time TEXT NOT NULL,
                    signal_price REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    current_ltp REAL NOT NULL,
                    sl_price REAL NOT NULL,
                    target_price REAL NOT NULL,
                    entry_charges REAL NOT NULL DEFAULT 0.0,
                    capital_used REAL NOT NULL DEFAULT 0.0,
                    signal_reason TEXT NOT NULL DEFAULT '',
                    signal_key TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'simulation',
                    spot_entry REAL NOT NULL DEFAULT 0.0,
                    sl_spot REAL NOT NULL DEFAULT 0.0,
                    target_spot REAL NOT NULL DEFAULT 0.0,
                    spot_dir TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS paper_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    instrument_type TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    option_type TEXT NOT NULL DEFAULT '',
                    strike REAL NOT NULL DEFAULT 0.0,
                    lot_size INTEGER NOT NULL DEFAULT 1,
                    lots INTEGER NOT NULL DEFAULT 0,
                    qty INTEGER NOT NULL,
                    entry_time TEXT NOT NULL,
                    exit_time TEXT NOT NULL,
                    signal_price REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    exit_price REAL NOT NULL,
                    sl_price REAL NOT NULL,
                    target_price REAL NOT NULL,
                    entry_charges REAL NOT NULL DEFAULT 0.0,
                    exit_charges REAL NOT NULL DEFAULT 0.0,
                    total_charges REAL NOT NULL DEFAULT 0.0,
                    gross_pnl REAL NOT NULL,
                    net_pnl REAL NOT NULL,
                    return_pct REAL NOT NULL,
                    exit_reason TEXT NOT NULL,
                    signal_reason TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'simulation'
                );

                CREATE TABLE IF NOT EXISTS paper_daily_entries (
                    account_id TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    instrument_type TEXT NOT NULL,
                    signal_key TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (account_id, trade_date, symbol, instrument_type, signal_key)
                );

                CREATE TABLE IF NOT EXISTS paper_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    message TEXT NOT NULL
                );
                """
            )
            cols = {r["name"] for r in con.execute("PRAGMA table_info(paper_accounts)").fetchall()}
            if "entry_cutoff_time" not in cols:
                con.execute("ALTER TABLE paper_accounts ADD COLUMN entry_cutoff_time TEXT NOT NULL DEFAULT '13:30'")
            if "trailing_sl" not in cols:
                con.execute("ALTER TABLE paper_accounts ADD COLUMN trailing_sl INTEGER NOT NULL DEFAULT 0")
                con.execute("UPDATE paper_accounts SET trailing_sl = 1 WHERE account_id = 'nifty_signal'")
            pcols = {r["name"] for r in con.execute("PRAGMA table_info(paper_positions)").fetchall()}
            for cname, cdef in (
                ("spot_entry", "REAL NOT NULL DEFAULT 0.0"),
                ("sl_spot", "REAL NOT NULL DEFAULT 0.0"),
                ("target_spot", "REAL NOT NULL DEFAULT 0.0"),
                ("spot_dir", "TEXT NOT NULL DEFAULT ''"),
            ):
                if cname not in pcols:
                    con.execute(f"ALTER TABLE paper_positions ADD COLUMN {cname} {cdef}")
            now_s = _fmt_ts(_now_ist())
            for acc in DEFAULT_ACCOUNTS:
                con.execute(
                    """
                    INSERT OR IGNORE INTO paper_accounts (
                        account_id, label, short_label, description, enabled, trade_mode,
                        starting_capital, cash_balance, per_trade_capital, option_lots,
                        sl_pct, target_pct, spot_sl_pct, spot_target_pct,
                        max_open_trades, daily_loss_limit, entry_cutoff_time, auto_square_off_time,
                        include_charges, slippage_pct, trailing_sl, kill_switched_date, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)
                    """,
                    (
                        acc["account_id"], acc["label"], acc["short_label"], acc["description"],
                        acc["enabled"], acc["trade_mode"], acc["starting_capital"], acc["starting_capital"],
                        acc["per_trade_capital"], acc["option_lots"], acc["sl_pct"], acc["target_pct"],
                        acc["spot_sl_pct"], acc["spot_target_pct"], acc["max_open_trades"],
                        acc["daily_loss_limit"], acc["entry_cutoff_time"], acc["auto_square_off_time"],
                        acc["include_charges"], acc["slippage_pct"], acc["trailing_sl"], now_s,
                    ),
                )
            # One-time migration: restore original Strategy A/B/C & pause PDH accounts WITHOUT overwriting user toggles on future restarts
            cur_mig = con.execute(
                """
                UPDATE paper_accounts SET
                    label = ?, short_label = ?, description = ?, trailing_sl = 1, entry_cutoff_time = '15:00'
                WHERE account_id = 'nifty_signal' AND description LIKE '%41d PF 1.53%'
                """,
                (
                    "Strategy A — T1 Nifty Signal",
                    "T1 Nifty",
                    "9-EMA Cross + Vol (> prev 2) + RSI(14) + 3-OTM OI (1:2 RR)",
                ),
            )
            pdh_active = con.execute(
                "SELECT COUNT(*) AS c FROM paper_accounts WHERE account_id IN ('nifty_pdh_50', 'nifty_pdh_75') AND enabled = 1"
            ).fetchone()["c"]
            if cur_mig.rowcount > 0 or int(pdh_active) > 0:
                con.execute("UPDATE paper_accounts SET enabled = 1, trailing_sl = 1 WHERE account_id IN ('stock_star', 'stock_dstar')")
                con.execute("UPDATE paper_accounts SET enabled = 0 WHERE account_id IN ('nifty_pdh_50', 'nifty_pdh_75')")
            con.commit()

    def _log_event(self, con: sqlite3.Connection, account_id: str, event_type: str, message: str) -> None:
        con.execute(
            "INSERT INTO paper_events (ts, account_id, event_type, message) VALUES (?, ?, ?, ?)",
            (_fmt_ts(_now_ist()), account_id, event_type, message[:240]),
        )
        con.execute(
            "DELETE FROM paper_events WHERE id NOT IN (SELECT id FROM paper_events ORDER BY id DESC LIMIT 60)"
        )

    def _daily_realized_pnl(self, con: sqlite3.Connection, account_id: str, trade_date: str) -> float:
        row = con.execute(
            "SELECT COALESCE(SUM(net_pnl), 0.0) AS s FROM paper_trades WHERE account_id = ? AND trade_date = ?",
            (account_id, trade_date),
        ).fetchone()
        return float(row["s"] if row else 0.0)

    def _open_unrealized_pnl(self, con: sqlite3.Connection, account_id: str) -> float:
        rows = con.execute(
            "SELECT direction, entry_price, current_ltp, qty, entry_charges FROM paper_positions WHERE account_id = ?",
            (account_id,),
        ).fetchall()
        total = 0.0
        for r in rows:
            total += _calc_unrealized(r["direction"], r["entry_price"], r["current_ltp"], r["qty"]) - float(r["entry_charges"] or 0.0)
        return round(total, 2)

    def _close_position_locked(
        self,
        con: sqlite3.Connection,
        pos: sqlite3.Row,
        raw_exit_price: float,
        exit_reason: str,
        now_dt: datetime,
        include_charges: bool,
        slippage_pct: float,
    ) -> Dict[str, Any]:
        exit_side = "SELL" if pos["direction"] == "BUY" else "BUY"
        exit_price = _apply_slippage(raw_exit_price, exit_side, slippage_pct)
        qty = int(pos["qty"])
        inst_type = str(pos["instrument_type"])
        exit_charges = _calc_order_charges(exit_price * qty, inst_type, include_charges)
        entry_charges = float(pos["entry_charges"] or 0.0)
        total_charges = round(entry_charges + exit_charges, 2)
        gross_pnl = _calc_unrealized(pos["direction"], float(pos["entry_price"]), exit_price, qty)
        net_pnl = round(gross_pnl - total_charges, 2)
        capital_used = float(pos["capital_used"] or (float(pos["entry_price"]) * qty))
        ret_pct = round((net_pnl / capital_used) * 100.0, 2) if capital_used > 0 else 0.0

        # Return reserved capital + realized gross P&L - exit charges (entry_charges already deducted on entry)
        cash_return = round(capital_used + gross_pnl - exit_charges, 2)
        con.execute(
            "UPDATE paper_accounts SET cash_balance = MAX(0.0, cash_balance + ?), updated_at = ? WHERE account_id = ?",
            (cash_return, _fmt_ts(now_dt), pos["account_id"]),
        )
        con.execute("DELETE FROM paper_positions WHERE id = ?", (pos["id"],))
        con.execute(
            """
            INSERT INTO paper_trades (
                account_id, trade_date, symbol, instrument, instrument_type, direction,
                option_type, strike, lot_size, lots, qty, entry_time, exit_time,
                signal_price, entry_price, exit_price, sl_price, target_price,
                entry_charges, exit_charges, total_charges, gross_pnl, net_pnl,
                return_pct, exit_reason, signal_reason, mode
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pos["account_id"], pos["trade_date"], pos["symbol"], pos["instrument"], inst_type,
                pos["direction"], pos["option_type"], float(pos["strike"] or 0.0), int(pos["lot_size"] or 1),
                int(pos["lots"] or 0), qty, pos["entry_time"], _fmt_ts(now_dt),
                float(pos["signal_price"]), float(pos["entry_price"]), exit_price,
                float(pos["sl_price"]), float(pos["target_price"]),
                entry_charges, exit_charges, total_charges, gross_pnl, net_pnl,
                ret_pct, exit_reason, pos["signal_reason"], pos["mode"],
            ),
        )
        sign = "+" if net_pnl >= 0 else ""
        self._log_event(
            con,
            pos["account_id"],
            "EXIT",
            f"{exit_reason}: {pos['instrument']} @ ₹{exit_price:.2f} | Net {sign}₹{net_pnl:.2f}",
        )
        return {"id": pos["id"], "instrument": pos["instrument"], "exit_price": exit_price, "net_pnl": net_pnl, "reason": exit_reason}

    def _open_position_locked(
        self,
        con: sqlite3.Connection,
        acc: sqlite3.Row,
        trade_date: str,
        symbol: str,
        instrument: str,
        instrument_type: str,
        direction: str,
        raw_price: float,
        lot_size: int,
        option_type: str,
        strike: float,
        signal_reason: str,
        signal_key: str,
        mode: str,
        now_dt: datetime,
        override_sl: Optional[float] = None,
        override_target: Optional[float] = None,
        spot_entry: float = 0.0,
        sl_spot: float = 0.0,
        target_spot: float = 0.0,
        spot_dir: str = "",
    ) -> Optional[str]:
        account_id = acc["account_id"]
        if raw_price <= 0:
            return None

        # Duplicate check first (actual atomic INSERT claim runs ONLY after cooldown/max-open/kill-switch/cash pass)
        dup = con.execute(
            """
            SELECT 1 FROM paper_daily_entries
            WHERE account_id = ? AND trade_date = ? AND symbol = ? AND instrument_type = ? AND signal_key = ?
            """,
            (account_id, trade_date, symbol, instrument_type, signal_key),
        ).fetchone()
        if dup:
            return None

        # Anti-re-entry cooldown: wait 5 minutes (300s) after ANY exit on same (account, symbol)
        last_exit = con.execute(
            """
            SELECT exit_time FROM paper_trades
            WHERE account_id = ? AND symbol = ?
            ORDER BY id DESC LIMIT 1
            """,
            (account_id, symbol),
        ).fetchone()
        if last_exit and last_exit["exit_time"]:
            try:
                exit_dt = datetime.strptime(str(last_exit["exit_time"]), "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
                if 0 <= (now_dt - exit_dt).total_seconds() < 300.0:
                    return None
            except Exception:
                pass

        # Max open trades guard
        open_cnt = con.execute(
            "SELECT COUNT(*) AS c FROM paper_positions WHERE account_id = ?",
            (account_id,),
        ).fetchone()["c"]
        if int(open_cnt) >= int(acc["max_open_trades"]):
            return None

        # Daily loss limit kill-switch guard
        daily_loss_lim = float(acc["daily_loss_limit"] or 0.0)
        if daily_loss_lim > 0:
            if acc["kill_switched_date"] == trade_date:
                return None
            day_pnl = self._daily_realized_pnl(con, account_id, trade_date) + self._open_unrealized_pnl(con, account_id)
            if day_pnl <= -daily_loss_lim:
                con.execute(
                    "UPDATE paper_accounts SET kill_switched_date = ?, updated_at = ? WHERE account_id = ?",
                    (trade_date, _fmt_ts(now_dt), account_id),
                )
                self._log_event(
                    con, account_id, "KILL_SWITCH",
                    f"Daily loss limit -₹{daily_loss_lim:.0f} hit (P&L ₹{day_pnl:.0f}). Auto-Bot paused today.",
                )
                return None

        include_charges = bool(acc["include_charges"])
        slippage_pct = float(acc["slippage_pct"] or 0.0)
        entry_price = _apply_slippage(raw_price, direction, slippage_pct)
        cash_avail = float(acc["cash_balance"])

        if instrument_type == "OPTION":
            ls = max(1, int(lot_size or 1))
            lots = max(1, int(acc["option_lots"] or 1))
            qty = ls * lots
            capital_used = round(entry_price * qty, 2)
        else:
            ls = 1
            lots = 0
            alloc = max(1000.0, float(acc["per_trade_capital"] or 20000.0))
            qty = int(alloc // entry_price)
            if qty <= 0:
                self._log_event(con, account_id, "SKIP", f"{symbol}: price ₹{entry_price:.2f} > per-trade ₹{alloc:.0f}")
                con.execute(
                    "INSERT OR IGNORE INTO paper_daily_entries VALUES (?, ?, ?, ?, ?)",
                    (account_id, trade_date, symbol, instrument_type, signal_key),
                )
                return None
            capital_used = round(entry_price * qty, 2)

        entry_charges = round(_calc_order_charges(capital_used, instrument_type, include_charges), 2)
        needed = round(capital_used + entry_charges, 2)
        if needed > cash_avail:
            self._log_event(
                con, account_id, "SKIP",
                f"{instrument}: need ₹{needed:.0f} > available ₹{cash_avail:.0f}",
            )
            con.execute(
                "INSERT OR IGNORE INTO paper_daily_entries VALUES (?, ?, ?, ?, ?)",
                (account_id, trade_date, symbol, instrument_type, signal_key),
            )
            return None

        if instrument_type == "OPTION":
            sl_p = max(0.05, float(acc["sl_pct"] or 15.0)) / 100.0
            tgt_p = max(0.1, float(acc["target_pct"] or 30.0)) / 100.0
        else:
            sl_p = max(0.05, float(acc["spot_sl_pct"] or 0.50)) / 100.0
            tgt_p = max(0.1, float(acc["spot_target_pct"] or 1.00)) / 100.0

        if override_sl is not None and override_target is not None and override_sl > 0 and override_target > 0:
            sl_price = round(float(override_sl), 2)
            target_price = round(float(override_target), 2)
        elif direction == "SELL":
            sl_price = round(entry_price * (1.0 + sl_p), 2)
            target_price = round(max(0.05, entry_price * (1.0 - tgt_p)), 2)
        else:
            sl_price = round(max(0.05, entry_price * (1.0 - sl_p)), 2)
            target_price = round(entry_price * (1.0 + tgt_p), 2)

        # Atomic claim inside BEGIN IMMEDIATE transaction (after all temporary guards passed!)
        cur = con.execute(
            """
            INSERT OR IGNORE INTO paper_daily_entries (account_id, trade_date, symbol, instrument_type, signal_key)
            VALUES (?, ?, ?, ?, ?)
            """,
            (account_id, trade_date, symbol, instrument_type, signal_key),
        )
        if cur.rowcount == 0:
            return None

        con.execute(
            "UPDATE paper_accounts SET cash_balance = cash_balance - ?, updated_at = ? WHERE account_id = ?",
            (needed, _fmt_ts(now_dt), account_id),
        )
        con.execute(
            """
            INSERT INTO paper_positions (
                account_id, trade_date, symbol, instrument, instrument_type, direction,
                option_type, strike, lot_size, lots, qty, entry_time, signal_price,
                entry_price, current_ltp, sl_price, target_price, entry_charges,
                capital_used, signal_reason, signal_key, mode,
                spot_entry, sl_spot, target_spot, spot_dir
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id, trade_date, symbol, instrument, instrument_type, direction,
                option_type, float(strike or 0.0), ls, lots, qty, _fmt_ts(now_dt),
                round(raw_price, 2), entry_price, round(raw_price, 2), sl_price, target_price,
                entry_charges, capital_used, signal_reason[:160], signal_key, mode,
                round(float(spot_entry or 0.0), 2), round(float(sl_spot or 0.0), 2),
                round(float(target_spot or 0.0), 2), str(spot_dir or ""),
            ),
        )
        con.execute(
            "INSERT OR IGNORE INTO paper_daily_entries VALUES (?, ?, ?, ?, ?)",
            (account_id, trade_date, symbol, instrument_type, signal_key),
        )
        self._log_event(
            con, account_id, "ENTRY",
            f"AUTO {direction} {instrument} x{qty} @ ₹{entry_price:.2f} | SL ₹{sl_price:.2f} / Tgt ₹{target_price:.2f}",
        )
        return instrument

    def step(self, feed: Dict[str, Any], now_override: Optional[datetime] = None) -> None:
        """Advance virtual positions & Auto-Bot entries from in-memory market feed (non-blocking)."""
        now_t = time.time()
        if now_override is None and now_t - self._last_step_ts < 0.85:
            return
        self._last_step_ts = now_t

        if not feed:
            return
        now_dt = now_override.astimezone(IST) if now_override is not None else _now_ist()
        trade_date = now_dt.date().isoformat()
        mode = str(feed.get("mode", "simulation"))
        # Strict mode isolation: never apply live prices to simulation DB or vice versa
        if mode != self.db_mode:
            return
        market_open = bool(feed.get("market_open", False))
        feed_stale = bool(mode == "live" and feed.get("feed_stale", False))
        allow_auto_entries = (market_open and not feed_stale) if mode == "live" else True
        now_hm = (now_dt.hour, now_dt.minute)
        quotes_eq: Dict[str, float] = feed.get("stock_ltps") or {}
        quotes_opt: Dict[str, Dict[str, Any]] = feed.get("stock_options") or {}
        nifty_spot = float(feed.get("nifty_ltp") or 0.0)
        nifty_opts: Dict[str, Dict[str, Any]] = feed.get("nifty_options") or {}
        nifty_sig: Optional[Dict[str, Any]] = feed.get("nifty_signal")
        stock_matches: List[Dict[str, Any]] = feed.get("stock_matches") or []

        with self._lock, self._conn() as con:
            con.execute("BEGIN IMMEDIATE")
            accounts = {
                r["account_id"]: r
                for r in con.execute("SELECT * FROM paper_accounts").fetchall()
            }

            if feed_stale and market_open and (now_t - self._last_stale_log_ts) >= 60.0:
                age = float(feed.get("feed_age_sec", 0.0) or 0.0)
                if age < 9000.0:
                    self._last_stale_log_ts = now_t
                    self._log_event(
                        con, "nifty_signal", "STALE_FEED",
                        f"Live WebSocket feed stale ({age:.0f}s without ticks) — Auto-Bot entries & SL/Tgt checks paused.",
                    )

            # 1. Update live LTP on all open positions & check auto-exit rules
            open_rows = con.execute("SELECT * FROM paper_positions").fetchall()
            for pos in open_rows:
                acc = accounts.get(pos["account_id"])
                if not acc:
                    continue
                ltp = self._resolve_position_ltp(pos, nifty_spot, nifty_opts, quotes_eq, quotes_opt)
                if ltp and ltp > 0 and not feed_stale:
                    con.execute("UPDATE paper_positions SET current_ltp = ? WHERE id = ?", (round(ltp, 2), pos["id"]))
                else:
                    ltp = float(pos["current_ltp"] or pos["entry_price"])

                use_tsl = bool(acc["trailing_sl"]) if "trailing_sl" in acc.keys() else False
                pos_sl_spot = float(pos["sl_spot"] or 0.0) if "sl_spot" in pos.keys() else 0.0
                pos_tgt_spot = float(pos["target_spot"] or 0.0) if "target_spot" in pos.keys() else 0.0
                pos_sp_entry = float(pos["spot_entry"] or 0.0) if "spot_entry" in pos.keys() else 0.0
                pos_sp_dir = str(pos["spot_dir"] or "") if "spot_dir" in pos.keys() else ""
                track_by_spot = bool(pos_sl_spot > 0 and pos_tgt_spot > 0 and nifty_spot > 0 and pos["symbol"] in ("NIFTY", "NIFTY 50"))

                # Smart Breakeven Trailing Stop-Loss (ONLY when account has trailing_sl enabled and feed is fresh)
                if use_tsl and not feed_stale:
                    if track_by_spot:
                        if pos_sp_dir == "LONG" and pos_sl_spot < pos_sp_entry < pos_tgt_spot:
                            half_sp = pos_sp_entry + (pos_tgt_spot - pos_sp_entry) * 0.5
                            if nifty_spot >= half_sp:
                                con.execute("UPDATE paper_positions SET sl_spot = ? WHERE id = ?", (round(pos_sp_entry, 2), pos["id"]))
                                self._log_event(
                                    con, pos["account_id"], "TRAIL_SL",
                                    f"Breakeven Lock (Spot): {pos['instrument']} Spot SL ₹{pos_sl_spot:.2f} → ₹{pos_sp_entry:.2f}",
                                )
                                pos_sl_spot = pos_sp_entry
                        elif pos_sp_dir == "SHORT" and pos_tgt_spot < pos_sp_entry < pos_sl_spot:
                            half_sp = pos_sp_entry - (pos_sp_entry - pos_tgt_spot) * 0.5
                            if nifty_spot <= half_sp:
                                con.execute("UPDATE paper_positions SET sl_spot = ? WHERE id = ?", (round(pos_sp_entry, 2), pos["id"]))
                                self._log_event(
                                    con, pos["account_id"], "TRAIL_SL",
                                    f"Breakeven Lock (Spot): {pos['instrument']} Spot SL ₹{pos_sl_spot:.2f} → ₹{pos_sp_entry:.2f}",
                                )
                                pos_sl_spot = pos_sp_entry
                    else:
                        entry_p = float(pos["entry_price"])
                        sl_p = float(pos["sl_price"])
                        tgt_p = float(pos["target_price"])
                        if pos["direction"] == "BUY" and sl_p < entry_p < tgt_p:
                            if ltp >= entry_p + (tgt_p - entry_p) * 0.5:
                                con.execute("UPDATE paper_positions SET sl_price = ? WHERE id = ?", (round(entry_p, 2), pos["id"]))
                                self._log_event(
                                    con, pos["account_id"], "TRAIL_SL",
                                    f"Breakeven Lock: {pos['instrument']} SL moved ₹{sl_p:.2f} → ₹{entry_p:.2f}",
                                )
                                pos = con.execute("SELECT * FROM paper_positions WHERE id = ?", (pos["id"],)).fetchone()
                        elif pos["direction"] == "SELL" and tgt_p < entry_p < sl_p:
                            if ltp <= entry_p - (entry_p - tgt_p) * 0.5:
                                con.execute("UPDATE paper_positions SET sl_price = ? WHERE id = ?", (round(entry_p, 2), pos["id"]))
                                self._log_event(
                                    con, pos["account_id"], "TRAIL_SL",
                                    f"Breakeven Lock: {pos['instrument']} SL moved ₹{sl_p:.2f} → ₹{entry_p:.2f}",
                                )
                                pos = con.execute("SELECT * FROM paper_positions WHERE id = ?", (pos["id"],)).fetchone()

                # Check Auto Square-Off time & SL / Target (skip SL/Target/TSL on stale frozen ticks)
                sq_h, sq_m = _parse_hhmm(acc["auto_square_off_time"], (15, 15))
                is_past_day = str(pos["trade_date"]) < trade_date
                is_sq_time = (now_dt.hour, now_dt.minute) >= (sq_h, sq_m) and market_open and not feed_stale
                exit_reason = ""
                if is_past_day:
                    exit_reason = "Missed 15:15 (Overnight)"
                    self._log_event(
                        con, pos["account_id"], "OVERNIGHT",
                        f"{pos['instrument']} carried from {pos['trade_date']} (missed 15:15 exit — app closed or WS stale); closed at next available price.",
                    )
                elif is_sq_time:
                    exit_reason = f"{acc['auto_square_off_time']} Auto Sq-Off"
                elif feed_stale:
                    exit_reason = ""
                elif track_by_spot:
                    if pos_sp_dir == "LONG":
                        if nifty_spot <= pos_sl_spot:
                            exit_reason = "Breakeven SL" if (use_tsl and abs(pos_sl_spot - pos_sp_entry) < 0.05) else "Stop-Loss"
                        elif nifty_spot >= pos_tgt_spot:
                            exit_reason = "Target"
                    elif pos_sp_dir == "SHORT":
                        if nifty_spot >= pos_sl_spot:
                            exit_reason = "Breakeven SL" if (use_tsl and abs(pos_sl_spot - pos_sp_entry) < 0.05) else "Stop-Loss"
                        elif nifty_spot <= pos_tgt_spot:
                            exit_reason = "Target"
                elif pos["direction"] == "BUY":
                    if ltp <= float(pos["sl_price"]):
                        exit_reason = "Breakeven SL" if (use_tsl and abs(float(pos["sl_price"]) - float(pos["entry_price"])) < 0.05) else "Stop-Loss"
                    elif ltp >= float(pos["target_price"]):
                        exit_reason = "Target"
                else:
                    if ltp >= float(pos["sl_price"]):
                        exit_reason = "Breakeven SL" if (use_tsl and abs(float(pos["sl_price"]) - float(pos["entry_price"])) < 0.05) else "Stop-Loss"
                    elif ltp <= float(pos["target_price"]):
                        exit_reason = "Target"

                if exit_reason:
                    self._close_position_locked(
                        con, pos, ltp, exit_reason, now_dt,
                        bool(acc["include_charges"]), float(acc["slippage_pct"] or 0.0),
                    )
                    # Re-read updated account cash for later checks
                    accounts[acc["account_id"]] = con.execute(
                        "SELECT * FROM paper_accounts WHERE account_id = ?", (acc["account_id"],)
                    ).fetchone()

            # 2. Check daily loss kill-switch across open positions (and finish closing if earlier trigger happened while feed_stale)
            for acc_id, acc in list(accounts.items()):
                lim = float(acc["daily_loss_limit"] or 0.0)
                if lim <= 0 or not int(acc["enabled"]):
                    continue
                if acc["kill_switched_date"] == trade_date:
                    if not feed_stale:
                        rem_pos = con.execute("SELECT * FROM paper_positions WHERE account_id = ?", (acc_id,)).fetchall()
                        if rem_pos:
                            for kpos in rem_pos:
                                kltp = float(kpos["current_ltp"] or kpos["entry_price"])
                                self._close_position_locked(
                                    con, kpos, kltp, "Daily Loss Kill-Switch", now_dt,
                                    bool(acc["include_charges"]), float(acc["slippage_pct"] or 0.0),
                                )
                            self._log_event(
                                con, acc_id, "KILL_SWITCH",
                                f"WS feed recovered — closed {len(rem_pos)} remaining kill-switched position(s).",
                            )
                            accounts[acc_id] = con.execute(
                                "SELECT * FROM paper_accounts WHERE account_id = ?", (acc_id,)
                            ).fetchone()
                    continue
                day_pnl = self._daily_realized_pnl(con, acc_id, trade_date) + self._open_unrealized_pnl(con, acc_id)
                if day_pnl <= -lim:
                    con.execute(
                        "UPDATE paper_accounts SET kill_switched_date = ?, updated_at = ? WHERE account_id = ?",
                        (trade_date, _fmt_ts(now_dt), acc_id),
                    )
                    closed_ks = 0
                    if not feed_stale:
                        ks_positions = con.execute("SELECT * FROM paper_positions WHERE account_id = ?", (acc_id,)).fetchall()
                        for kpos in ks_positions:
                            kltp = float(kpos["current_ltp"] or kpos["entry_price"])
                            self._close_position_locked(
                                con, kpos, kltp, "Daily Loss Kill-Switch", now_dt,
                                bool(acc["include_charges"]), float(acc["slippage_pct"] or 0.0),
                            )
                            closed_ks += 1
                    self._log_event(
                        con, acc_id, "KILL_SWITCH",
                        f"Daily loss limit -₹{lim:.0f} hit (P&L ₹{day_pnl:.0f}). Auto-Bot paused today"
                        + (f" & closed {closed_ks} open pos." if closed_ks else "."),
                    )
                    accounts[acc_id] = con.execute(
                        "SELECT * FROM paper_accounts WHERE account_id = ?", (acc_id,)
                    ).fetchone()

            # 3. Auto-entry signals (Original 3 strategies: A = T1 Nifty, B = T2 Stock ★, C = T2 Stock ★★)
            if allow_auto_entries:
                nifty_sig_use: Optional[Dict[str, Any]] = feed.get("nifty_signal") or feed.get("nifty_5m_signal")

                # Strategy A: T1 Nifty Signal
                acc_n = accounts.get("nifty_signal")
                if acc_n and int(acc_n["enabled"]) and nifty_sig_use:
                    a_sq = _parse_hhmm(acc_n["auto_square_off_time"], (15, 15))
                    a_cut = _parse_hhmm(acc_n["entry_cutoff_time"], (15, 0))
                    n_time_ok = True if mode == "simulation" else (now_hm < a_sq and now_hm <= a_cut)
                    sig_side = str(nifty_sig_use.get("side", "")).upper()
                    sig_status = str(nifty_sig_use.get("outcome") or nifty_sig_use.get("status") or "OPEN").upper()
                    sig_ts = int(nifty_sig_use.get("entry_time") or nifty_sig_use.get("time") or 0)
                    sig_dt_iso = datetime.fromtimestamp(sig_ts, tz=IST).date().isoformat() if sig_ts > 0 else trade_date
                    sig_fresh_ok = True if mode == "simulation" else (sig_ts > 0 and (now_dt.timestamp() - sig_ts) <= 420.0)
                    if (
                        n_time_ok
                        and sig_fresh_ok
                        and sig_side in ("LONG", "SHORT")
                        and sig_status in ("OPEN", "ACTIVE")
                        and (mode == "simulation" or sig_dt_iso == trade_date)
                    ):
                        sig_key = f"NIFTY_{sig_ts}_{sig_side}"
                        sp_entry = float(nifty_sig_use.get("entry") or nifty_spot or 0.0)
                        sp_sl = float(nifty_sig_use.get("sl") or 0.0)
                        sp_tgt = float(nifty_sig_use.get("target") or 0.0)
                        label_reason = f"T1 Nifty {sig_side} (9EMA+Vol+RSI)"

                        already_past = False
                        if sp_sl > 0 and sp_tgt > 0 and nifty_spot > 0:
                            already_past = (
                                (sig_side == "LONG" and (nifty_spot <= sp_sl or nifty_spot >= sp_tgt))
                                or (sig_side == "SHORT" and (nifty_spot >= sp_sl or nifty_spot <= sp_tgt))
                            )
                        if already_past:
                            con.execute(
                                "INSERT OR IGNORE INTO paper_daily_entries (account_id, trade_date, symbol, instrument_type, signal_key) VALUES (?, ?, ?, ?, ?)",
                                ("nifty_signal", trade_date, "NIFTY", "OPTION" if str(acc_n["trade_mode"]) == "option" else "SPOT", sig_key),
                            )
                            if str(acc_n["trade_mode"]) == "both":
                                con.execute(
                                    "INSERT OR IGNORE INTO paper_daily_entries (account_id, trade_date, symbol, instrument_type, signal_key) VALUES (?, ?, ?, ?, ?)",
                                    ("nifty_signal", trade_date, "NIFTY 50", "SPOT", sig_key),
                                )
                            sk_k = f"nifty_signal|PAST|{sig_key}"
                            if sk_k not in self._skip_logged_keys:
                                self._skip_logged_keys.add(sk_k)
                                self._log_event(
                                    con, "nifty_signal", "SKIP",
                                    f"Late entry skipped ({label_reason}): spot ₹{nifty_spot:.2f} already past SL ₹{sp_sl:.2f} / Tgt ₹{sp_tgt:.2f}",
                                )
                        else:
                            t_mode = str(acc_n["trade_mode"])
                            want_spot = t_mode in ("spot", "both")
                            want_opt = t_mode in ("option", "both")
                            opt_side = "CE" if sig_side == "LONG" else "PE"
                            if want_spot and nifty_spot > 0:
                                dir_s = "BUY" if sig_side == "LONG" else "SELL"
                                self._open_position_locked(
                                    con, acc_n, trade_date, "NIFTY 50", "NIFTY 50 IDX", "SPOT", dir_s,
                                    nifty_spot, 1, "", 0.0, label_reason, sig_key, mode, now_dt,
                                    override_sl=sp_sl or None, override_target=sp_tgt or None,
                                    spot_entry=sp_entry, sl_spot=sp_sl, target_spot=sp_tgt, spot_dir=sig_side,
                                )
                                acc_n = con.execute("SELECT * FROM paper_accounts WHERE account_id = 'nifty_signal'").fetchone()
                            if want_opt:
                                nopt = nifty_opts.get(opt_side)
                                nopt_ltp = float(nopt.get("ltp") or 0.0) if nopt else 0.0
                                if not nopt or nopt_ltp <= 0:
                                    sk_k = f"nifty_signal|NOOPT|{sig_key}"
                                    if sk_k not in self._skip_logged_keys:
                                        self._skip_logged_keys.add(sk_k)
                                        self._log_event(
                                            con, "nifty_signal", "SKIP",
                                            f"Missing live ATM {opt_side} option quote for {label_reason}",
                                        )
                                else:
                                    self._open_position_locked(
                                        con, acc_n, trade_date, "NIFTY",
                                        str(nopt.get("contract_name") or f"NIFTY {opt_side}"),
                                        "OPTION", "BUY", nopt_ltp,
                                        int(nopt.get("lot_size") or 65), opt_side,
                                        float(nopt.get("strike") or 0.0),
                                        f"T1 Nifty {sig_side} → {opt_side}", sig_key, mode, now_dt,
                                        spot_entry=sp_entry, sl_spot=sp_sl, target_spot=sp_tgt, spot_dir=sig_side,
                                    )

                # Strategy B (stock_star: stars >= 1) & Strategy C (stock_dstar: stars >= 2)
                for acc_id, min_stars in (("stock_star", 1), ("stock_dstar", 2)):
                    acc_s = accounts.get(acc_id)
                    if not acc_s or not int(acc_s["enabled"]):
                        continue
                    s_sq = _parse_hhmm(acc_s["auto_square_off_time"], (15, 15))
                    s_cut = _parse_hhmm(acc_s["entry_cutoff_time"], (10, 30))
                    if mode == "live" and not (now_hm < s_sq and now_hm <= s_cut):
                        continue
                    t_mode = str(acc_s["trade_mode"])
                    want_spot = t_mode in ("spot", "both")
                    want_opt = t_mode in ("option", "both")
                    for m in stock_matches:
                        stars = int(m.get("stars") or 0)
                        if stars < min_stars:
                            continue
                        sym = str(m.get("symbol") or "")
                        m_side = str(m.get("side") or "gainer").lower()
                        if not sym:
                            continue
                        sig_key = m_side  # Prevents double buy when stock upgrades ★ -> ★★
                        reason = (
                            "★★ 9:15 EMA+Vol + 3-OTM OI" if stars >= 2 else "★ 9:15 EMA+Vol"
                        ) + f" ({'Gainer' if m_side == 'gainer' else 'Loser'})"
                        if want_spot:
                            ltp_s = float(m.get("ltp") or quotes_eq.get(sym) or 0.0)
                            if ltp_s > 0:
                                dir_s = "SELL" if m_side == "loser" else "BUY"
                                self._open_position_locked(
                                    con, acc_s, trade_date, sym, f"{sym} EQ", "SPOT", dir_s,
                                    ltp_s, 1, "", 0.0, reason, sig_key, mode, now_dt,
                                )
                                acc_s = con.execute("SELECT * FROM paper_accounts WHERE account_id = ?", (acc_id,)).fetchone()
                        if want_opt:
                            opt_type = "PE" if m_side == "loser" else "CE"
                            opt_info = quotes_opt.get(f"{sym}:{opt_type}")
                            if opt_info and float(opt_info.get("ltp") or 0.0) > 0:
                                self._open_position_locked(
                                    con, acc_s, trade_date, sym,
                                    str(opt_info.get("contract_name") or f"{sym} {opt_type}"),
                                    "OPTION", "BUY", float(opt_info["ltp"]),
                                    int(opt_info.get("lot_size") or 1), opt_type,
                                    float(opt_info.get("strike") or 0.0),
                                    f"{reason} → {opt_type}", sig_key, mode, now_dt,
                                )
                                acc_s = con.execute("SELECT * FROM paper_accounts WHERE account_id = ?", (acc_id,)).fetchone()

            con.commit()

    def _resolve_position_ltp(
        self,
        pos: sqlite3.Row,
        nifty_spot: float,
        nifty_opts: Dict[str, Dict[str, Any]],
        quotes_eq: Dict[str, float],
        quotes_opt: Dict[str, Dict[str, Any]],
    ) -> float:
        sym = str(pos["symbol"])
        inst_type = str(pos["instrument_type"])
        if inst_type == "SPOT":
            if sym == "NIFTY 50" or sym == "NIFTY":
                return nifty_spot
            return float(quotes_eq.get(sym) or 0.0)
        opt_type = str(pos["option_type"] or "CE")
        if sym == "NIFTY":
            # STRICT exact contract_name match (includes expiry tag in live mode) so rollover never mixes weeks!
            c_name = str(pos["instrument"])
            for info in nifty_opts.values():
                if info.get("contract_name") == c_name:
                    return float(info.get("ltp") or 0.0)
            direct = quotes_opt.get(f"CONTRACT:{c_name}")
            if direct and float(direct.get("ltp") or 0.0) > 0:
                return float(direct["ltp"])
            return 0.0
        c_name = str(pos["instrument"])
        direct = quotes_opt.get(f"CONTRACT:{c_name}")
        if direct and float(direct.get("ltp") or 0.0) > 0:
            return float(direct["ltp"])
        alt = quotes_opt.get(f"{sym}:{opt_type}")
        if alt and alt.get("contract_name") == c_name:
            return float(alt.get("ltp") or 0.0)
        return 0.0

    def update_account_settings(self, account_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock, self._conn() as con:
            row = con.execute("SELECT * FROM paper_accounts WHERE account_id = ?", (account_id,)).fetchone()
            if not row:
                raise KeyError(f"Unknown account: {account_id}")
            t_mode = str(updates.get("trade_mode", row["trade_mode"])).lower()
            if t_mode not in ("spot", "option", "both"):
                t_mode = row["trade_mode"]
            enabled = 1 if updates.get("enabled", bool(row["enabled"])) else 0
            per_trade = max(1000.0, min(10000000.0, float(updates.get("per_trade_capital", row["per_trade_capital"]))))
            lots = max(1, min(50, int(updates.get("option_lots", row["option_lots"]))))
            sl_pct = max(0.5, min(90.0, float(updates.get("sl_pct", row["sl_pct"]))))
            tgt_pct = max(1.0, min(500.0, float(updates.get("target_pct", row["target_pct"]))))
            spot_sl = max(0.1, min(500.0, float(updates.get("spot_sl_pct", row["spot_sl_pct"]))))
            spot_tgt = max(0.2, min(1000.0, float(updates.get("spot_target_pct", row["spot_target_pct"]))))
            max_open = max(1, min(20, int(updates.get("max_open_trades", row["max_open_trades"]))))
            daily_lim = max(0.0, min(5000000.0, float(updates.get("daily_loss_limit", row["daily_loss_limit"]))))
            cut_default = (15, 0) if account_id == "nifty_signal" else (10, 30)
            cut_h, cut_m = _parse_hhmm(str(updates.get("entry_cutoff_time", row["entry_cutoff_time"])).strip(), cut_default)
            cut_time = f"{cut_h:02d}:{cut_m:02d}"
            sq_time = str(updates.get("auto_square_off_time", row["auto_square_off_time"])).strip()
            sq_h, sq_m = _parse_hhmm(sq_time, (15, 15))
            sq_time = f"{sq_h:02d}:{sq_m:02d}"
            inc_chg = 1 if updates.get("include_charges", bool(row["include_charges"])) else 0
            use_tsl = 1 if updates.get("trailing_sl", bool(row["trailing_sl"])) else 0
            slip = max(0.0, min(2.0, float(updates.get("slippage_pct", row["slippage_pct"]))))
            con.execute(
                """
                UPDATE paper_accounts SET
                    enabled = ?, trade_mode = ?, per_trade_capital = ?, option_lots = ?,
                    sl_pct = ?, target_pct = ?, spot_sl_pct = ?, spot_target_pct = ?,
                    max_open_trades = ?, daily_loss_limit = ?, entry_cutoff_time = ?, auto_square_off_time = ?,
                    include_charges = ?, slippage_pct = ?, trailing_sl = ?, updated_at = ?
                WHERE account_id = ?
                """,
                (
                    enabled, t_mode, per_trade, lots, sl_pct, tgt_pct, spot_sl, spot_tgt,
                    max_open, daily_lim, cut_time, sq_time, inc_chg, slip, use_tsl, _fmt_ts(_now_ist()), account_id,
                ),
            )
            self._log_event(con, account_id, "CONFIG", f"Updated: Auto={'ON' if enabled else 'OFF'}, Mode={t_mode.upper()}, Lots={lots}")
            con.commit()
        return self.get_state()

    def get_open_contract_names(self) -> List[str]:
        """Return distinct open option contract names so live WS keeps them subscribed across restart/relogin."""
        with self._lock, self._conn() as con:
            rows = con.execute(
                "SELECT DISTINCT instrument FROM paper_positions WHERE instrument_type = 'OPTION'"
            ).fetchall()
        return [str(r["instrument"]) for r in rows if r["instrument"]]

    def reset_account(self, account_id: str, starting_capital: Optional[float] = None) -> Dict[str, Any]:
        with self._lock, self._conn() as con:
            row = con.execute("SELECT * FROM paper_accounts WHERE account_id = ?", (account_id,)).fetchone()
            if not row:
                raise KeyError(f"Unknown account: {account_id}")
            if starting_capital is not None:
                sc_val = float(starting_capital)
                if not math.isfinite(sc_val) or sc_val < 1000.0 or sc_val > 100_000_000.0:
                    raise ValueError("starting_capital must be finite and between 1,000 and 10,00,00,000")
                cap = sc_val
            else:
                cap = float(row["starting_capital"])
            con.execute("DELETE FROM paper_positions WHERE account_id = ?", (account_id,))
            con.execute("DELETE FROM paper_trades WHERE account_id = ?", (account_id,))
            con.execute("DELETE FROM paper_daily_entries WHERE account_id = ?", (account_id,))
            con.execute(
                """
                UPDATE paper_accounts SET
                    starting_capital = ?, cash_balance = ?, kill_switched_date = '', updated_at = ?
                WHERE account_id = ?
                """,
                (cap, cap, _fmt_ts(_now_ist()), account_id),
            )
            self._log_event(con, account_id, "RESET", f"Account reset to ₹{cap:,.0f}")
            con.commit()
        return self.get_state()

    def exit_position(self, pos_id: int) -> Dict[str, Any]:
        with self._lock, self._conn() as con:
            pos = con.execute("SELECT * FROM paper_positions WHERE id = ?", (pos_id,)).fetchone()
            if not pos:
                raise KeyError(f"Open position #{pos_id} not found")
            acc = con.execute("SELECT * FROM paper_accounts WHERE account_id = ?", (pos["account_id"],)).fetchone()
            ltp = float(pos["current_ltp"] or pos["entry_price"])
            self._close_position_locked(
                con, pos, ltp, "Manual Exit", _now_ist(),
                bool(acc["include_charges"]) if acc else True,
                float(acc["slippage_pct"] or 0.0) if acc else 0.0,
            )
            con.commit()
        return self.get_state()

    def square_off_all(self, account_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock, self._conn() as con:
            if account_id:
                rows = con.execute("SELECT * FROM paper_positions WHERE account_id = ?", (account_id,)).fetchall()
            else:
                rows = con.execute("SELECT * FROM paper_positions").fetchall()
            accounts = {r["account_id"]: r for r in con.execute("SELECT * FROM paper_accounts").fetchall()}
            now_dt = _now_ist()
            for pos in rows:
                acc = accounts.get(pos["account_id"])
                ltp = float(pos["current_ltp"] or pos["entry_price"])
                self._close_position_locked(
                    con, pos, ltp, "Manual Sq-Off All", now_dt,
                    bool(acc["include_charges"]) if acc else True,
                    float(acc["slippage_pct"] or 0.0) if acc else 0.0,
                )
            con.commit()
        return self.get_state()

    def export_csv(self, account_id: str) -> str:
        with self._lock, self._conn() as con:
            if account_id == "all":
                rows = con.execute("SELECT * FROM paper_trades ORDER BY id DESC").fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM paper_trades WHERE account_id = ? ORDER BY id DESC", (account_id,)
                ).fetchall()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "Account", "Date", "Symbol", "Instrument", "Type", "Direction",
            "Qty", "Lots", "Entry Time", "Exit Time", "Signal Price",
            "Entry Price", "Exit Price", "SL", "Target", "Charges",
            "Gross PnL", "Net PnL", "Return %", "Exit Reason", "Signal Reason", "Mode",
        ])
        for r in rows:
            writer.writerow([
                r["account_id"], r["trade_date"], r["symbol"], r["instrument"], r["instrument_type"],
                r["direction"], r["qty"], r["lots"], r["entry_time"], r["exit_time"],
                r["signal_price"], r["entry_price"], r["exit_price"], r["sl_price"], r["target_price"],
                r["total_charges"], r["gross_pnl"], r["net_pnl"], r["return_pct"],
                r["exit_reason"], r["signal_reason"], r["mode"],
            ])
        return buf.getvalue()

    def get_state(self, feed_meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        today_iso = _now_ist().date().isoformat()
        with self._lock, self._conn() as con:
            acc_rows = con.execute("SELECT * FROM paper_accounts").fetchall()
            pos_rows = con.execute("SELECT * FROM paper_positions ORDER BY id DESC").fetchall()
            # Aggregate stats over ALL closed trades; return latest 200 rows to UI table
            all_trade_rows = con.execute("SELECT * FROM paper_trades ORDER BY id DESC").fetchall()
            event_rows = con.execute("SELECT * FROM paper_events ORDER BY id DESC LIMIT 30").fetchall()

        pos_by_acc: Dict[str, List[Dict[str, Any]]] = {aid: [] for aid in _ACCOUNT_ORDER}
        positions_out: List[Dict[str, Any]] = []
        meta_nifty_ltp = float((feed_meta or {}).get("nifty_ltp") or 0.0)
        for r in pos_rows:
            d = dict(r)
            unreal = _calc_unrealized(d["direction"], float(d["entry_price"]), float(d["current_ltp"]), int(d["qty"]))
            d["unrealized_gross"] = unreal
            d["unrealized_net"] = round(unreal - float(d["entry_charges"] or 0.0), 2)
            # Progress between SL (0%) and Target (100%) — use Nifty spot levels for spot-tracked Nifty trades!
            sl_sp = float(d.get("sl_spot") or 0.0)
            tgt_sp = float(d.get("target_spot") or 0.0)
            sp_dir = str(d.get("spot_dir") or "")
            if sl_sp > 0 and tgt_sp > 0 and meta_nifty_ltp > 0 and d.get("symbol") in ("NIFTY", "NIFTY 50"):
                if sp_dir == "SHORT":
                    span = sl_sp - tgt_sp
                    d["progress_pct"] = round(max(0.0, min(100.0, ((sl_sp - meta_nifty_ltp) / span) * 100.0)), 1) if span > 0 else 50.0
                else:
                    span = tgt_sp - sl_sp
                    d["progress_pct"] = round(max(0.0, min(100.0, ((meta_nifty_ltp - sl_sp) / span) * 100.0)), 1) if span > 0 else 50.0
            else:
                sl_p, tgt_p, cur_p = float(d["sl_price"]), float(d["target_price"]), float(d["current_ltp"])
                if d["direction"] == "SELL":
                    span = sl_p - tgt_p
                    d["progress_pct"] = round(max(0.0, min(100.0, ((sl_p - cur_p) / span) * 100.0)), 1) if span > 0 else 50.0
                else:
                    span = tgt_p - sl_p
                    d["progress_pct"] = round(max(0.0, min(100.0, ((cur_p - sl_p) / span) * 100.0)), 1) if span > 0 else 50.0
            positions_out.append(d)
            pos_by_acc.setdefault(d["account_id"], []).append(d)

        trades_by_acc: Dict[str, List[Dict[str, Any]]] = {aid: [] for aid in _ACCOUNT_ORDER}
        all_trades_dicts: List[Dict[str, Any]] = []
        for r in all_trade_rows:
            d = dict(r)
            all_trades_dicts.append(d)
            trades_by_acc.setdefault(d["account_id"], []).append(d)
        trades_out = all_trades_dicts[:200]

        accounts_out: List[Dict[str, Any]] = []
        tot_start = tot_cash = tot_inv = tot_unreal_net = tot_unreal_gross = tot_real = tot_today = 0.0
        acc_map = {r["account_id"]: dict(r) for r in acc_rows}
        for aid in _ACCOUNT_ORDER:
            a = acc_map.get(aid)
            if not a:
                continue
            ap = pos_by_acc.get(aid, [])
            at = trades_by_acc.get(aid, [])
            invested = round(sum(float(p["capital_used"] or 0.0) for p in ap), 2)
            unreal_gross = round(sum(float(p["unrealized_gross"] or 0.0) for p in ap), 2)
            unreal = round(sum(float(p["unrealized_net"] or 0.0) for p in ap), 2)
            realized = round(sum(float(t["net_pnl"] or 0.0) for t in at), 2)
            today_real = round(sum(float(t["net_pnl"] or 0.0) for t in at if t["trade_date"] == today_iso), 2)
            wins = sum(1 for t in at if float(t["net_pnl"] or 0.0) > 0)
            losses = sum(1 for t in at if float(t["net_pnl"] or 0.0) <= 0)
            win_rate = round((wins / len(at)) * 100.0, 1) if at else 0.0
            gross_wins = sum(float(t["net_pnl"]) for t in at if float(t["net_pnl"]) > 0)
            gross_loss = abs(sum(float(t["net_pnl"]) for t in at if float(t["net_pnl"]) < 0))
            profit_factor = round(gross_wins / gross_loss, 2) if gross_loss > 0 else (9.99 if gross_wins > 0 else 0.0)
            # Max drawdown on realized equity curve (all trades)
            peak = float(a["starting_capital"])
            eq = peak
            max_dd = 0.0
            for t in reversed(at):
                eq += float(t["net_pnl"] or 0.0)
                if eq > peak:
                    peak = eq
                dd = eq - peak
                if dd < max_dd:
                    max_dd = dd
            total_charges = round(sum(float(t["total_charges"] or 0.0) for t in at), 2)
            # entry_charges was already deducted from cash_balance on entry; add unrealized_gross to avoid double deduction
            equity = round(float(a["cash_balance"]) + invested + unreal_gross, 2)
            a["enabled"] = bool(a["enabled"])
            a["include_charges"] = bool(a["include_charges"])
            a["trailing_sl"] = bool(a.get("trailing_sl", 0))
            a["invested"] = invested
            a["unrealized_pnl"] = unreal
            a["unrealized_gross"] = unreal_gross
            a["realized_pnl"] = realized
            a["total_pnl"] = round(realized + unreal, 2)
            a["today_pnl"] = round(today_real + unreal, 2)
            a["equity"] = equity
            a["open_count"] = len(ap)
            a["closed_count"] = len(at)
            a["wins"] = wins
            a["losses"] = losses
            a["win_rate"] = win_rate
            a["profit_factor"] = profit_factor
            a["max_drawdown"] = round(max_dd, 2)
            a["total_charges"] = total_charges
            a["kill_switched_today"] = (a.get("kill_switched_date") == today_iso)
            accounts_out.append(a)

            tot_start += float(a["starting_capital"])
            tot_cash += float(a["cash_balance"])
            tot_inv += invested
            tot_unreal_net += unreal
            tot_unreal_gross += unreal_gross
            tot_real += realized
            tot_today += a["today_pnl"]

        return {
            "ok": True,
            "zero_broker_orders": True,
            "db_mode": self.db_mode,
            "today": today_iso,
            "server_time_ist": _fmt_ts(_now_ist()),
            "meta": feed_meta or {},
            "summary": {
                "total_starting": round(tot_start, 2),
                "total_cash": round(tot_cash, 2),
                "total_invested": round(tot_inv, 2),
                "total_unrealized": round(tot_unreal_net, 2),
                "total_unrealized_gross": round(tot_unreal_gross, 2),
                "total_realized": round(tot_real, 2),
                "total_pnl": round(tot_real + tot_unreal_net, 2),
                "total_today_pnl": round(tot_today, 2),
                "total_equity": round(tot_cash + tot_inv + tot_unreal_gross, 2),
                "open_positions": len(positions_out),
                "closed_trades": len(all_trades_dicts),
                "trades_showing": len(trades_out),
            },
            "accounts": accounts_out,
            "positions": positions_out,
            "trades": trades_out,
            "events": [dict(e) for e in event_rows],
        }


paper_engine_live = PaperTradingEngine(LIVE_PAPER_DB_PATH, db_mode="live")
paper_engine_sim = PaperTradingEngine(SIM_PAPER_DB_PATH, db_mode="simulation")
paper_engine = paper_engine_live


def get_paper_engine(mode: str) -> PaperTradingEngine:
    return paper_engine_live if str(mode).lower() == "live" else paper_engine_sim
