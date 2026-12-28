"""Automated unit tests verifying all Paper Trading & Strategy regression fixes."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.indicators import evaluate_915_strategy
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
            # Afternoon (13:00 IST) after 10:30 cutoff -> must NOT open 9:15 trade
            pe.step(feed, now_override=datetime(2026, 12, 28, 13, 0, tzinfo=IST))
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

            # Morning (09:20 IST) within cutoff -> MUST open trade in BOTH stock_star and stock_dstar
            pe.step(feed, now_override=datetime(2026, 12, 28, 9, 20, tzinfo=IST))
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 2)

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

    def test_star_to_double_star_upgrade_no_double_buy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            now_dt = datetime(2026, 12, 28, 9, 25, tzinfo=IST)
            # First tick: stock is ★ (1 star) -> only Strategy B (stock_star) buys
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": {},
                    "nifty_signal": None,
                    "stock_ltps": {"TCS": 4000.0},
                    "stock_options": {},
                    "stock_matches": [{"symbol": "TCS", "side": "gainer", "stars": 1, "ltp": 4000.0}],
                },
                now_override=now_dt,
            )
            st1 = pe.get_state()
            self.assertEqual([p["account_id"] for p in st1["positions"]], ["stock_star"])

            # Second tick: same stock upgrades to ★★ (2 stars) -> Strategy C buys ONCE, Strategy B must NOT double buy
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": {},
                    "nifty_signal": None,
                    "stock_ltps": {"TCS": 4000.0},
                    "stock_options": {},
                    "stock_matches": [{"symbol": "TCS", "side": "gainer", "stars": 2, "ltp": 4000.0}],
                },
                now_override=now_dt + timedelta(seconds=5),
            )
            st2 = pe.get_state()
            self.assertEqual(sorted(p["account_id"] for p in st2["positions"]), ["stock_dstar", "stock_star"])

    def test_anti_reentry_cooldown_after_manual_exit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "sim.db", db_mode="simulation")
            opts = {
                "CE": {"contract_name": "NIFTY 24200 CE", "strike": 24200.0, "option_type": "CE", "ltp": 130.0, "lot_size": 65}
            }
            t0 = datetime(2026, 12, 28, 13, 30, tzinfo=IST)
            pe.step(
                {
                    "mode": "simulation",
                    "market_open": True,
                    "nifty_ltp": 24200.0,
                    "nifty_options": opts,
                    "nifty_signal": {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 24200.0, "sl": 24170.0, "target": 24260.0},
                    "stock_ltps": {},
                    "stock_options": {},
                    "stock_matches": [],
                },
                now_override=t0,
            )
            st1 = pe.get_state()
            self.assertEqual(st1["summary"]["open_positions"], 1)
            pe.exit_position(st1["positions"][0]["id"])
            # Force exit_time to match t0 + 10s so 300s cooldown is deterministic
            with pe._conn() as con:
                con.execute("UPDATE paper_trades SET exit_time = ?", ((t0 + timedelta(seconds=10)).strftime("%Y-%m-%d %H:%M:%S"),))
                con.commit()

            # 1 second after manual exit with NEW signal timestamp -> MUST NOT re-enter!
            pe.step(
                {
                    "mode": "simulation",
                    "market_open": True,
                    "nifty_ltp": 24200.0,
                    "nifty_options": opts,
                    "nifty_signal": {"side": "LONG", "outcome": "ACTIVE", "entry_time": int((t0 + timedelta(seconds=11)).timestamp()), "entry": 24200.0, "sl": 24170.0, "target": 24260.0},
                    "stock_ltps": {},
                    "stock_options": {},
                    "stock_matches": [],
                },
                now_override=t0 + timedelta(seconds=11),
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

    def test_breakeven_trailing_sl_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            pe.update_account_settings("stock_star", {"slippage_pct": 0.0, "spot_sl_pct": 0.5, "spot_target_pct": 1.0})
            t0 = datetime(2026, 12, 28, 9, 25, tzinfo=IST)
            base_feed = {
                "mode": "live",
                "market_open": True,
                "nifty_ltp": 25700.0,
                "nifty_options": {},
                "nifty_signal": None,
                "stock_ltps": {"TCS": 1000.0},
                "stock_options": {},
                "stock_matches": [{"symbol": "TCS", "side": "gainer", "stars": 1, "ltp": 1000.0}],
            }
            pe.step(base_feed, now_override=t0)
            pos = pe.get_state()["positions"][0]
            self.assertEqual(pos["sl_price"], 995.0)
            # Move halfway to target (1005.0 = +0.5% = +1R) -> SL MUST lock to entry 1000.0
            f2 = dict(base_feed)
            f2["stock_ltps"] = {"TCS": 1005.5}
            pe.step(f2, now_override=t0 + timedelta(seconds=5))
            pos2 = pe.get_state()["positions"][0]
            self.assertEqual(pos2["sl_price"], 1000.0)

    def test_bug4_live_and_sim_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            live_pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            sim_pe = PaperTradingEngine(Path(td) / "sim.db", db_mode="simulation")
            sim_feed = {
                "mode": "simulation",
                "market_open": True,
                "nifty_ltp": 25700.0,
                "nifty_options": {},
                "nifty_signal": None,
                "stock_ltps": {"TCS": 4000.0},
                "stock_options": {},
                "stock_matches": [{"symbol": "TCS", "side": "gainer", "stars": 1, "ltp": 4000.0}],
            }
            # Live engine MUST ignore simulation feed
            live_pe.step(sim_feed, now_override=datetime(2026, 12, 28, 9, 25, tzinfo=IST))
            self.assertEqual(live_pe.get_state()["summary"]["open_positions"], 0)
            # Sim engine accepts simulation feed
            sim_pe.step(sim_feed, now_override=datetime(2026, 12, 28, 9, 25, tzinfo=IST))
            self.assertEqual(sim_pe.get_state()["summary"]["open_positions"], 1)

    def test_bug5_equity_does_not_double_count_entry_charges(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            # Zero slippage so math is exact
            pe.update_account_settings("stock_star", {"slippage_pct": 0.0, "include_charges": True})
            feed = {
                "mode": "live",
                "market_open": True,
                "nifty_ltp": 25700.0,
                "nifty_options": {},
                "nifty_signal": None,
                "stock_ltps": {"TCS": 1000.0},
                "stock_options": {},
                "stock_matches": [{"symbol": "TCS", "side": "gainer", "stars": 1, "ltp": 1000.0}],
            }
            pe.step(feed, now_override=datetime(2026, 12, 28, 9, 25, tzinfo=IST))
            st = pe.get_state()
            acc = [a for a in st["accounts"] if a["account_id"] == "stock_star"][0]
            pos = st["positions"][0]
            expected_equity = round(100000.0 - pos["entry_charges"], 2)
            self.assertEqual(acc["equity"], expected_equity)

    def test_bug6_stats_computed_over_all_trades_beyond_200(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            # Insert 250 trades directly (150 wins of +100, 100 losses of -50 -> total net = +10000, WR = 60.0%)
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
                        ) VALUES ('stock_star','2026-12-28','TCS','TCS EQ','SPOT','BUY','',0,1,0,10,
                                  '2026-12-28 09:20:00','2026-12-28 10:00:00',1000,1000,1010,995,1010,
                                  10,10,20,?, ?, 1.0,'Target','test','live')
                        """,
                        (pnl + 20.0, pnl),
                    )
                con.commit()
            st = pe.get_state()
            acc = [a for a in st["accounts"] if a["account_id"] == "stock_star"][0]
            self.assertEqual(len(st["trades"]), 200)
            self.assertEqual(st["summary"]["closed_trades"], 250)
            self.assertEqual(acc["closed_count"], 250)
            self.assertEqual(acc["realized_pnl"], 10000.0)
            self.assertEqual(acc["win_rate"], 60.0)
            self.assertEqual(acc["total_charges"], 5000.0)


if __name__ == "__main__":
    unittest.main()
