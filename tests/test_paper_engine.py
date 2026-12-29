"""Automated unit tests verifying all Paper Trading & Strategy regression fixes."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.indicators import evaluate_915_strategy
from app.nifty_signals import (
    build_option_chart_signals,
    evaluate_nifty_ema9_oi_signals,
    resolve_option_trade_from_candles,
)
from app.paper_engine import PaperTradingEngine

IST = timezone(timedelta(hours=5, minutes=30))


class PaperEngineRegressionTests(unittest.TestCase):
    def test_bug1_first_date_iso_present_and_live_entry_cutoff(self) -> None:
        # Build prev day candles (2026-12-24) + today 09:15 candle (2026-12-28)
        base_prev = datetime(2026, 12, 24, 9, 15, tzinfo=IST)
        prev_day = [
            {
                "time": int((base_prev + timedelta(minutes=i * 5)).timestamp()),
                "open": 100.0 + i * 0.2,
                "high": 101.0 + i * 0.2,
                "low": 99.5 + i * 0.2,
                "close": 100.5 + i * 0.2,
                "volume": 1000,
            }
            for i in range(12)
        ]
        today_bar = {
            "time": int(datetime(2026, 12, 28, 9, 15, tzinfo=IST).timestamp()),
            "open": 101.8,
            "high": 104.0,
            "low": 101.5,
            "close": 103.5,
            "volume": 5000,
        }
        strat = evaluate_915_strategy(prev_day + [today_bar], side="gainer")
        self.assertEqual(strat["first_date_iso"], "2026-12-28")
        self.assertIn("28 Dec", strat["first_date"])

        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            feed = {
                "mode": "live",
                "market_open": True,
                "nifty_ltp": 25700.0,
                "nifty_options": {},
                "nifty_signal": None,
                "stock_ltps": {"TCS": 4000.0},
                "stock_options": {},
                "stock_matches": [{"symbol": "TCS", "side": "gainer", "stars": 2, "ltp": 4000.0}],
            }
            # Stock matches (Strategy B/C removed) must NEVER open trades at any time
            pe.step(feed, now_override=datetime(2026, 12, 28, 9, 20, tzinfo=IST))
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)
            pe.step(feed, now_override=datetime(2026, 12, 28, 13, 0, tzinfo=IST))
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

            # Strategy A (nifty_signal) entry_cutoff_time = 15:00: blocked at 15:05, allowed at 10:01
            nifty_opts = {
                "CE": {"contract_name": "NIFTY 25700 CE", "strike": 25700.0, "option_type": "CE", "ltp": 150.0, "lot_size": 65}
            }
            pe.step(
                {
                    **feed,
                    "nifty_options": nifty_opts,
                    "nifty_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(datetime(2026, 12, 28, 15, 4, tzinfo=IST).timestamp()),
                        "entry": 25700.0,
                        "sl": 25670.0,
                        "target": 25760.0,
                    },
                },
                now_override=datetime(2026, 12, 28, 15, 5, tzinfo=IST),
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

            pe.step(
                {
                    **feed,
                    "nifty_options": nifty_opts,
                    "nifty_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(datetime(2026, 12, 28, 10, 0, tzinfo=IST).timestamp()),
                        "entry": 25700.0,
                        "sl": 25670.0,
                        "target": 25760.0,
                    },
                },
                now_override=datetime(2026, 12, 28, 10, 1, tzinfo=IST),
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 1)

    def test_bug2_closed_nifty_signal_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            now_dt = datetime(2026, 12, 28, 11, 0, tzinfo=IST)
            feed = {
                "mode": "live",
                "market_open": True,
                "nifty_ltp": 25750.0,
                "nifty_options": {
                    "CE": {"contract_name": "NIFTY 25750 CE", "strike": 25750.0, "option_type": "CE", "ltp": 140.0, "lot_size": 65}
                },
                # Real nifty_signals.py schema uses entry_time + outcome
                "nifty_signal": {
                    "side": "LONG",
                    "outcome": "TARGET",
                    "entry_time": int(datetime(2026, 12, 28, 10, 59, tzinfo=IST).timestamp()),
                    "entry": 25700.0,
                    "sl": 25670.0,
                    "target": 25760.0,
                },
                "stock_ltps": {},
                "stock_options": {},
                "stock_matches": [],
            }
            pe.step(feed, now_override=now_dt)
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

    def test_nifty_multiple_fresh_signals_same_day_and_stale_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            opts = {
                "CE": {"contract_name": "NIFTY 25700 CE", "strike": 25700.0, "option_type": "CE", "ltp": 150.0, "lot_size": 65}
            }
            # 1) Stale ACTIVE signal from 10:00 at 14:00 -> MUST skip (>180s old)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": opts,
                    "nifty_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(datetime(2026, 12, 28, 10, 0, tzinfo=IST).timestamp()),
                        "entry": 25700.0,
                        "sl": 25670.0,
                        "target": 25760.0,
                    },
                    "stock_ltps": {},
                    "stock_options": {},
                    "stock_matches": [],
                },
                now_override=datetime(2026, 12, 28, 14, 0, tzinfo=IST),
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

            # 2) First fresh ACTIVE LONG signal at 10:01 (entry_time 10:00) -> MUST enter
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": opts,
                    "nifty_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(datetime(2026, 12, 28, 10, 0, tzinfo=IST).timestamp()),
                        "entry": 25700.0,
                        "sl": 25670.0,
                        "target": 25760.0,
                    },
                    "stock_ltps": {},
                    "stock_options": {},
                    "stock_matches": [],
                },
                now_override=datetime(2026, 12, 28, 10, 1, tzinfo=IST),
            )
            st1 = pe.get_state()
            self.assertEqual(st1["summary"]["open_positions"], 1)
            pe.exit_position(st1["positions"][0]["id"])

            # 3) Second distinct fresh ACTIVE LONG signal at 10:16 (entry_time 10:15) -> MUST also enter!
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": opts,
                    "nifty_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(datetime(2026, 12, 28, 10, 15, tzinfo=IST).timestamp()),
                        "entry": 25700.0,
                        "sl": 25670.0,
                        "target": 25760.0,
                    },
                    "stock_ltps": {},
                    "stock_options": {},
                    "stock_matches": [],
                },
                now_override=datetime(2026, 12, 28, 10, 16, tzinfo=IST),
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 1)
            self.assertEqual(pe.get_state()["summary"]["closed_trades"], 1)

    def test_bug3_no_new_entry_after_square_off_time(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            now_dt = datetime(2026, 12, 28, 15, 16, tzinfo=IST)
            feed = {
                "mode": "live",
                "market_open": True,
                "nifty_ltp": 25700.0,
                "nifty_options": {
                    "CE": {"contract_name": "NIFTY 25700 CE", "strike": 25700.0, "option_type": "CE", "ltp": 150.0, "lot_size": 65}
                },
                "nifty_signal": {
                    "side": "LONG",
                    "outcome": "ACTIVE",
                    "entry_time": int(datetime(2026, 12, 28, 15, 14, tzinfo=IST).timestamp()),
                    "entry": 25700.0,
                    "sl": 25670.0,
                    "target": 25760.0,
                },
                "stock_ltps": {"TCS": 4000.0},
                "stock_options": {},
                "stock_matches": [{"symbol": "TCS", "side": "gainer", "stars": 2, "ltp": 4000.0}],
            }
            pe.step(feed, now_override=now_dt)
            st = pe.get_state()
            self.assertEqual(st["summary"]["open_positions"], 0)
            self.assertEqual(st["summary"]["closed_trades"], 0)

    def test_config_exposes_app_host(self) -> None:
        from app.config import get_settings
        cfg = get_settings()
        self.assertIn("APP_HOST", cfg)
        self.assertTrue(bool(cfg["APP_HOST"]))

    def test_only_strategy_a_active_and_stock_strategies_removed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            st0 = pe.get_state()
            self.assertEqual([a["account_id"] for a in st0["accounts"]], ["nifty_signal"])
            self.assertEqual(st0["summary"]["total_starting"], 50000.0)

            # Legacy stock_star / stock_dstar settings & resets must be rejected
            with self.assertRaises(KeyError):
                pe.update_account_settings("stock_star", {"enabled": True})
            with self.assertRaises(KeyError):
                pe.reset_account("stock_dstar")

            # Seed legacy rows directly to simulate existing DB before Strategy B/C removal
            with pe._conn() as con:
                con.execute(
                    """
                    INSERT OR REPLACE INTO paper_accounts (
                        account_id, label, short_label, description, enabled, trade_mode,
                        starting_capital, cash_balance, per_trade_capital, option_lots,
                        sl_pct, target_pct, spot_sl_pct, spot_target_pct,
                        max_open_trades, daily_loss_limit, entry_cutoff_time, auto_square_off_time,
                        include_charges, slippage_pct, kill_switched_date, updated_at
                    ) VALUES ('stock_star','Legacy B','Stock ★','Legacy',1,'spot',
                              100000,100000,20000,1,15,30,0.5,1.0,3,3000,'10:30','15:15',1,0.1,'','2026-12-28 09:00:00')
                    """
                )
                con.execute(
                    """
                    INSERT INTO paper_trades (
                        account_id, trade_date, symbol, instrument, instrument_type, direction,
                        option_type, strike, lot_size, lots, qty, entry_time, exit_time,
                        signal_price, entry_price, exit_price, sl_price, target_price,
                        entry_charges, exit_charges, total_charges, gross_pnl, net_pnl,
                        return_pct, exit_reason, signal_reason, mode
                    ) VALUES ('stock_dstar','2026-12-28','TCS','TCS EQ','SPOT','BUY','',0,1,0,10,
                              '2026-12-28 09:20:00','2026-12-28 10:00:00',1000,1000,1010,995,1010,
                              10,10,20,100.0,80.0,1.0,'Target','legacy','live')
                    """
                )
                con.execute(
                    "INSERT INTO paper_events (ts, account_id, event_type, message) VALUES ('2026-12-28 09:20:00','stock_star','ENTRY','legacy')"
                )
                con.commit()

            # Re-init must disable legacy account without deleting historical rows
            pe2 = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            with pe2._conn() as con:
                legacy_enabled = con.execute(
                    "SELECT enabled FROM paper_accounts WHERE account_id = 'stock_star'"
                ).fetchone()["enabled"]
            self.assertEqual(legacy_enabled, 0)

            now_dt = datetime(2026, 12, 28, 9, 25, tzinfo=IST)
            # Neither 1★ nor 2★ stock matches should ever open a trade
            for stars in (1, 2):
                pe2.step(
                    {
                        "mode": "live",
                        "market_open": True,
                        "nifty_ltp": 25700.0,
                        "nifty_options": {},
                        "nifty_signal": None,
                        "stock_ltps": {"TCS": 4000.0},
                        "stock_options": {},
                        "stock_matches": [{"symbol": "TCS", "side": "gainer", "stars": stars, "ltp": 4000.0}],
                    },
                    now_override=now_dt + timedelta(seconds=stars * 5),
                )
            st = pe2.get_state()
            self.assertEqual([a["account_id"] for a in st["accounts"]], ["nifty_signal"])
            self.assertEqual(st["summary"]["total_starting"], 50000.0)
            self.assertEqual(st["summary"]["open_positions"], 0)
            self.assertEqual(st["summary"]["closed_trades"], 0)
            self.assertEqual(st["events"], [])
            csv_all = pe2.export_csv("all")
            self.assertNotIn("stock_dstar", csv_all)
            self.assertNotIn("stock_star", csv_all)

    def test_bug4_live_and_sim_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            live_pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            sim_pe = PaperTradingEngine(Path(td) / "sim.db", db_mode="simulation")
            now_dt = datetime(2026, 12, 28, 9, 25, tzinfo=IST)
            sim_feed = {
                "mode": "simulation",
                "market_open": True,
                "nifty_ltp": 25700.0,
                "nifty_options": {
                    "CE": {"contract_name": "NIFTY 25700 CE", "strike": 25700.0, "option_type": "CE", "ltp": 150.0, "lot_size": 65}
                },
                "nifty_signal": {
                    "side": "LONG",
                    "outcome": "ACTIVE",
                    "entry_time": int(now_dt.timestamp()),
                    "entry": 25700.0,
                    "sl": 25670.0,
                    "target": 25760.0,
                },
                "stock_ltps": {"TCS": 4000.0},
                "stock_options": {},
                "stock_matches": [],
            }
            # Live engine MUST ignore simulation feed
            live_pe.step(sim_feed, now_override=now_dt)
            self.assertEqual(live_pe.get_state()["summary"]["open_positions"], 0)
            # Sim engine accepts simulation feed
            sim_pe.step(sim_feed, now_override=now_dt)
            self.assertEqual(sim_pe.get_state()["summary"]["open_positions"], 1)

    def test_bug5_equity_does_not_double_count_entry_charges(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            now_dt = datetime(2026, 12, 28, 9, 25, tzinfo=IST)
            # Zero slippage so math is exact
            pe.update_account_settings("nifty_signal", {"slippage_pct": 0.0, "include_charges": True})
            feed = {
                "mode": "live",
                "market_open": True,
                "nifty_ltp": 25700.0,
                "nifty_options": {
                    "CE": {"contract_name": "NIFTY 25700 CE", "strike": 25700.0, "option_type": "CE", "ltp": 150.0, "lot_size": 65}
                },
                "nifty_signal": {
                    "side": "LONG",
                    "outcome": "ACTIVE",
                    "entry_time": int(now_dt.timestamp()),
                    "entry": 25700.0,
                    "sl": 25670.0,
                    "target": 25760.0,
                },
                "stock_ltps": {},
                "stock_options": {},
                "stock_matches": [],
            }
            pe.step(feed, now_override=now_dt)
            st = pe.get_state()
            acc = [a for a in st["accounts"] if a["account_id"] == "nifty_signal"][0]
            pos = st["positions"][0]
            expected_equity = round(50000.0 - pos["entry_charges"], 2)
            self.assertEqual(acc["equity"], expected_equity)

    def test_bug6_stats_computed_over_all_trades_beyond_200(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            # Insert 250 Strategy A trades (150 wins of +100, 100 losses of -50 -> total net = +10000, WR = 60.0%)
            # plus 5 legacy stock_star trades that MUST be excluded from summary/stats.
            with pe._conn() as con:
                for i in range(250):
                    pnl = 100.0 if i < 150 else -50.0
                    con.execute(
                        """
                        INSERT INTO paper_trades (
                            account_id, trade_date, symbol, instrument, instrument_type, direction,
                            option_type, strike, lot_size, lots, qty, entry_time, exit_time,
                            signal_price, entry_price, exit_price, sl_price, target_price,
                            entry_charges, exit_charges, total_charges, gross_pnl, net_pnl,
                            return_pct, exit_reason, signal_reason, mode
                        ) VALUES ('nifty_signal','2026-12-28','NIFTY','NIFTY 25700 CE','OPTION','BUY','CE',25700,65,1,65,
                                  '2026-12-28 09:20:00','2026-12-28 10:00:00',150,150,155,130,180,
                                  10,10,20,?, ?, 1.0,'Target','test','live')
                        """,
                        (pnl + 20.0, pnl),
                    )
                for _ in range(5):
                    con.execute(
                        """
                        INSERT INTO paper_trades (
                            account_id, trade_date, symbol, instrument, instrument_type, direction,
                            option_type, strike, lot_size, lots, qty, entry_time, exit_time,
                            signal_price, entry_price, exit_price, sl_price, target_price,
                            entry_charges, exit_charges, total_charges, gross_pnl, net_pnl,
                            return_pct, exit_reason, signal_reason, mode
                        ) VALUES ('stock_star','2026-12-28','TCS','TCS EQ','SPOT','BUY','',0,1,0,10,
                                  '2026-12-28 09:20:00','2026-12-28 10:00:00',1000,1000,1010,995,1010,
                                  10,10,20,500.0,480.0,1.0,'Target','legacy','live')
                        """
                    )
                con.commit()
            st = pe.get_state()
            acc = [a for a in st["accounts"] if a["account_id"] == "nifty_signal"][0]
            self.assertEqual(len(st["trades"]), 200)
            self.assertEqual(st["summary"]["closed_trades"], 250)
            self.assertEqual(acc["closed_count"], 250)
            self.assertEqual(acc["realized_pnl"], 10000.0)
            self.assertEqual(acc["win_rate"], 60.0)
            self.assertEqual(acc["total_charges"], 5000.0)

    def test_new_nifty_ema9_vol_strategy_long_short_rr_and_today_only(self) -> None:
        # Build flat prev-day warm-up candles around 100.0 (2026-12-28)
        prev_base = datetime(2026, 12, 28, 15, 0, tzinfo=IST)
        candles = []
        for idx in range(12):
            c = {
                "time": int((prev_base + timedelta(minutes=idx)).timestamp()),
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "volume": 100,
            }
            # Include a valid LONG cross on the previous day — must NOT appear in output
            if idx == 10:
                c.update({"open": 98.0, "high": 104.0, "low": 97.0, "close": 103.0, "volume": 500})
            if idx == 11:
                c.update({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 100})
            candles.append(c)

        # Today (2026-12-29):
        t0 = datetime(2026, 12, 29, 9, 15, tzinfo=IST)
        today_bars = [
            # 09:15 prev-2 bar (low=96, high=101, vol=100)
            {"open": 100.0, "high": 101.0, "low": 96.0, "close": 99.0, "volume": 100},
            # 09:16 prev-1 bar (low=94, high=100, vol=120) -> min prev-2 low = 94.0
            {"open": 99.0, "high": 100.0, "low": 94.0, "close": 98.0, "volume": 120},
            # 09:17 LONG cross: green, open(97.5) < ema9(~99.x) < close(103.0), vol 300 > 120 & 100
            {"open": 97.5, "high": 104.0, "low": 97.0, "close": 103.0, "volume": 300},
            # 09:18 hits LONG target: entry=103, sl=94-3=91, risk=12, target=103+18=121
            {"open": 103.0, "high": 122.0, "low": 102.0, "close": 120.0, "volume": 150},
            # 09:19 prev-2 bar for short (high=118, low=110, vol=100)
            {"open": 115.0, "high": 118.0, "low": 110.0, "close": 114.0, "volume": 100},
            # 09:20 prev-1 bar for short (high=124, low=111, vol=110) -> max prev-2 high = 124.0
            {"open": 114.0, "high": 124.0, "low": 111.0, "close": 115.0, "volume": 110},
            # 09:21 Rejected SHORT cross (vol 90 <= prev-1 vol 110)
            {"open": 115.0, "high": 116.0, "low": 90.0, "close": 92.0, "volume": 90},
            # 09:22 Valid SHORT cross: red, open > ema9 > close, vol 400 > 110 & 90
            {"open": 112.0, "high": 113.0, "low": 95.0, "close": 96.0, "volume": 400},
            # 09:23 neutral bar
            {"open": 96.0, "high": 97.0, "low": 95.0, "close": 96.0, "volume": 100},
        ]
        for k, b in enumerate(today_bars):
            candles.append({"time": int((t0 + timedelta(minutes=k)).timestamp()), **b})

        t_long = int((t0 + timedelta(minutes=2)).timestamp())   # 09:17
        t_short = int((t0 + timedelta(minutes=7)).timestamp())  # 09:22

        # Without OI data -> MUST return zero signals
        res_empty = evaluate_nifty_ema9_oi_signals(candles, oi_by_time={}, timeframe="1m", is_market_open=False)
        self.assertEqual(res_empty["signals"], [])

        # Wrong-side OI (Call > Put on LONG, Put > Call on SHORT) -> MUST block both signals
        res_wrong = evaluate_nifty_ema9_oi_signals(
            candles,
            oi_by_time={
                t_long: (8000000.0, 5000000.0),   # Call > Put blocks LONG
                t_short: (4000000.0, 7000000.0),  # Put > Call blocks SHORT
            },
            timeframe="1m",
            is_market_open=False,
        )
        self.assertEqual(res_wrong["signals"], [])

        # Matching OI (Put > Call for LONG, Call > Put for SHORT) -> both pass
        res = evaluate_nifty_ema9_oi_signals(
            candles,
            oi_by_time={
                t_long: (5000000.0, 9000000.0),   # Put > Call -> BUY
                t_short: (9500000.0, 4500000.0),  # Call > Put -> SELL
            },
            timeframe="1m",
            is_market_open=False,
        )
        sigs = res["signals"]
        # Only today's signals (no 2026-12-28 trade), and 09:21 low-vol cross must be rejected
        self.assertTrue(all(s["date"] == "2026-12-29" for s in sigs))
        self.assertEqual([s["entry_time_str"] for s in sigs], ["09:17", "09:22"])

        long_sig = sigs[0]
        self.assertEqual(long_sig["side"], "LONG")
        self.assertEqual(long_sig["entry"], 103.0)
        self.assertEqual(long_sig["sl"], 91.0)  # min(96, 94) - 3
        self.assertEqual(long_sig["risk"], 12.0)
        self.assertEqual(long_sig["target"], 121.0)  # 103 + 1.5 * 12
        self.assertEqual(long_sig["outcome"], "TARGET")
        self.assertEqual(long_sig["pnl"], 18.0)
        self.assertGreater(long_sig["put_oi"], long_sig["call_oi"])

        short_sig = sigs[1]
        self.assertEqual(short_sig["side"], "SHORT")
        self.assertEqual(short_sig["entry"], 96.0)
        self.assertEqual(short_sig["sl"], 127.0)  # max(124, 116) + 3
        self.assertEqual(short_sig["risk"], 31.0)
        self.assertEqual(short_sig["target"], 49.5)  # 96 - 1.5 * 31
        self.assertEqual(short_sig["outcome"], "ACTIVE")
        self.assertGreater(short_sig["call_oi"], short_sig["put_oi"])
        self.assertEqual(long_sig["sl_time_str"], "09:16")
        self.assertEqual(long_sig["opt_type"], "CE")
        self.assertEqual(short_sig["sl_time_str"], "09:20")
        self.assertEqual(short_sig["opt_type"], "PE")

    def test_itm_option_mapping_and_concurrent_sync_replay(self) -> None:
        t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
        # Option candles for ITM PE (09:59 SL bar low=50, 10:00 entry close=60 -> risk=10, tgt=75, risk_rs=650)
        # 10:01 concurrent second entry close=62, SL bar 10:00 low=56 -> risk=6, tgt=71, risk_rs=390
        opt_bars = [
            {"time": int((t0 + timedelta(minutes=-1)).timestamp()), "open": 52.0, "high": 55.0, "low": 50.0, "close": 54.0, "volume": 1000},
            {"time": int((t0 + timedelta(minutes=0)).timestamp()), "open": 56.0, "high": 61.0, "low": 56.0, "close": 60.0, "volume": 1200},
            {"time": int((t0 + timedelta(minutes=1)).timestamp()), "open": 60.0, "high": 63.0, "low": 59.0, "close": 62.0, "volume": 1400},
            {"time": int((t0 + timedelta(minutes=2)).timestamp()), "open": 62.0, "high": 72.0, "low": 61.0, "close": 71.0, "volume": 1500},  # hits #2 Target (71)
            {"time": int((t0 + timedelta(minutes=3)).timestamp()), "open": 71.0, "high": 76.0, "low": 70.0, "close": 75.5, "volume": 1600},  # hits #1 Target (75)
        ]
        sig1 = {
            "side": "SHORT", "date": "2026-12-29",
            "entry_time": opt_bars[1]["time"], "entry_time_str": "10:00",
            "sl_time": opt_bars[0]["time"], "sl_time_str": "09:59",
        }
        sig2 = {
            "side": "SHORT", "date": "2026-12-29",
            "entry_time": opt_bars[2]["time"], "entry_time_str": "10:01",
            "sl_time": opt_bars[1]["time"], "sl_time_str": "10:00",
        }
        tr1 = resolve_option_trade_from_candles(sig1, opt_bars, "NIFTY 25250 PE", 25250.0, "PE", lot_size=65)
        tr2 = resolve_option_trade_from_candles(sig2, opt_bars, "NIFTY 25250 PE", 25250.0, "PE", lot_size=65)
        self.assertIsNotNone(tr1)
        self.assertIsNotNone(tr2)
        self.assertEqual(tr1["entry_price"], 60.0)
        self.assertEqual(tr1["sl_price"], 50.0)
        self.assertEqual(tr1["target_price"], 75.0)
        self.assertEqual(tr1["risk_rs"], 650.0)
        self.assertEqual(tr1["exit_reason"], "Target")

        self.assertEqual(tr2["entry_price"], 62.0)
        self.assertEqual(tr2["sl_price"], 56.0)
        self.assertEqual(tr2["target_price"], 71.0)
        self.assertEqual(tr2["risk_rs"], 390.0)
        self.assertEqual(tr2["exit_reason"], "Target")

        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            st = pe.sync_today_chart_trades([tr1, tr2], starting_capital=50000.0)
            self.assertEqual(st["summary"]["total_starting"], 50000.0)
            self.assertEqual(st["summary"]["closed_trades"], 2)
            self.assertEqual(st["accounts"][0]["option_lots"], 1)
            self.assertEqual(st["accounts"][0]["max_open_trades"], 10)
            self.assertEqual(sorted(t["risk_rs"] for t in st["trades"]), [390.0, 650.0])
            self.assertGreater(st["summary"]["total_realized"], 0.0)

        # Verify build_option_chart_signals filters matching side & formats 1-lot ₹ metrics for option chart
        nifty_sigs_bundle = {
            "signals": [
                {**sig1, "side": "SHORT"},
                {**sig2, "side": "SHORT"},
                {"side": "LONG", "date": "2026-12-29", "entry_time": opt_bars[1]["time"], "sl_time": opt_bars[0]["time"]},
            ],
            "stats": {"today_date": "2026-12-29"},
        }
        opt_ov = build_option_chart_signals(
            nifty_sigs_bundle, opt_bars, "NIFTY 25,250 PE", 25250.0, "PE",
            lot_size=65, timeframe="1m", is_market_open=False,
        )
        self.assertTrue(opt_ov["is_option"])
        self.assertEqual(opt_ov["option_type"], "PE")
        self.assertEqual(len(opt_ov["signals"]), 2)  # Only SHORT -> PE trades
        self.assertEqual(opt_ov["signals"][0]["entry"], 60.0)
        self.assertEqual(opt_ov["signals"][0]["sl"], 50.0)
        self.assertEqual(opt_ov["signals"][0]["target"], 75.0)
        self.assertEqual(opt_ov["signals"][0]["risk_rs"], 650.0)
        self.assertEqual(opt_ov["signals"][0]["pnl_rs"], 975.0)
        self.assertEqual(opt_ov["stats"]["wins"], 2)


if __name__ == "__main__":
    unittest.main()
