"""Automated unit tests for the 3 focused Nifty Paper Trading strategies & regressions."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.paper_engine import PaperTradingEngine

IST = timezone(timedelta(hours=5, minutes=30))


def _nifty_opts(ce_ltp: float = 150.0, pe_ltp: float = 140.0, strike: float = 25700.0) -> dict:
    return {
        "CE": {
            "contract_name": f"NIFTY {int(strike)} CE",
            "strike": strike,
            "option_type": "CE",
            "ltp": ce_ltp,
            "lot_size": 65,
        },
        "PE": {
            "contract_name": f"NIFTY {int(strike)} PE",
            "strike": strike,
            "option_type": "PE",
            "ltp": pe_ltp,
            "lot_size": 65,
        },
    }


class PaperEngineFocusedNiftyTests(unittest.TestCase):
    def test_exactly_three_focused_nifty_accounts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            st = pe.get_state()
            accs = st["accounts"]
            self.assertEqual(
                [a["account_id"] for a in accs],
                ["nifty_pdh_50", "nifty_pdh_75", "nifty_signal"],
            )
            self.assertEqual([a["trailing_sl"] for a in accs], [False, False, True])
            self.assertEqual([a["entry_cutoff_time"] for a in accs], ["13:30", "13:30", "14:45"])
            self.assertEqual(st["summary"]["total_starting"], 300000.0)

    def test_pdh_tracks_spot_sl_tgt_once_per_day_and_tsl_off(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 28, 9, 45, tzinfo=IST)
            sig = {
                "side": "LONG",
                "outcome": "ACTIVE",
                "entry_time": int(t0.timestamp()),
                "entry": 25700.0,
                "sl": 25650.0,
                "target": 25800.0,
            }
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": _nifty_opts(150.0),
                    "nifty_pdh_signal": sig,
                    "nifty_5m_signal": None,
                    "nifty_signal": None,
                },
                now_override=t0 + timedelta(seconds=10),
            )
            pos_by_acc = {p["account_id"]: p for p in pe.get_state()["positions"]}
            self.assertEqual(sorted(pos_by_acc.keys()), ["nifty_pdh_50", "nifty_pdh_75"])
            self.assertEqual(pos_by_acc["nifty_pdh_50"]["sl_spot"], 25650.0)
            self.assertEqual(pos_by_acc["nifty_pdh_50"]["target_spot"], 25800.0)
            self.assertEqual(pos_by_acc["nifty_pdh_75"]["sl_spot"], 25625.0)
            self.assertEqual(pos_by_acc["nifty_pdh_75"]["target_spot"], 25850.0)

            # Spot moves to 25755 (+55 pts > +1R for PDH 50/100) -> TSL is OFF so sl_spot MUST remain 25650.0
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25755.0,
                    "nifty_options": _nifty_opts(185.0),
                    "nifty_pdh_signal": sig,
                    "nifty_5m_signal": None,
                    "nifty_signal": None,
                },
                now_override=t0 + timedelta(minutes=5),
            )
            pos_after = {p["account_id"]: p for p in pe.get_state()["positions"]}
            self.assertEqual(pos_after["nifty_pdh_50"]["sl_spot"], 25650.0)
            self.assertEqual(pos_after["nifty_pdh_75"]["sl_spot"], 25625.0)

            # Spot hits 25805 -> PDH 50/100 exits on Target (Spot), PDH 75/150 stays OPEN
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25805.0,
                    "nifty_options": _nifty_opts(220.0),
                    "nifty_pdh_signal": sig,
                    "nifty_5m_signal": None,
                    "nifty_signal": None,
                },
                now_override=t0 + timedelta(minutes=10),
            )
            st = pe.get_state()
            self.assertEqual([p["account_id"] for p in st["positions"]], ["nifty_pdh_75"])
            self.assertEqual(st["trades"][0]["account_id"], "nifty_pdh_50")
            self.assertEqual(st["trades"][0]["exit_reason"], "Target")

            # Even with a brand new PDH signal later same day -> PDH 50/100 MUST NOT enter a 2nd time
            t2 = t0 + timedelta(hours=1)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25810.0,
                    "nifty_options": _nifty_opts(225.0),
                    "nifty_pdh_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(t2.timestamp()),
                        "entry": 25810.0,
                        "sl": 25760.0,
                        "target": 25910.0,
                    },
                    "nifty_5m_signal": None,
                    "nifty_signal": None,
                },
                now_override=t2 + timedelta(seconds=10),
            )
            self.assertEqual([p["account_id"] for p in pe.get_state()["positions"]], ["nifty_pdh_75"])

    def test_nifty_5m_tsl_locks_breakeven_on_spot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 28, 10, 0, tzinfo=IST)
            sig = {
                "side": "LONG",
                "outcome": "ACTIVE",
                "entry_time": int(t0.timestamp()),
                "entry": 25700.0,
                "sl": 25660.0,
                "target": 25780.0,
            }
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": _nifty_opts(150.0),
                    "nifty_5m_signal": sig,
                    "nifty_pdh_signal": None,
                    "nifty_signal": sig,
                },
                now_override=t0 + timedelta(seconds=5),
            )
            pos = pe.get_state()["positions"][0]
            self.assertEqual(pos["account_id"], "nifty_signal")
            self.assertEqual(pos["sl_spot"], 25660.0)

            # Spot moves to 25742 (+42 pts >= +1R=40 pts) -> TSL ON locks sl_spot to 25700.0!
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25742.0,
                    "nifty_options": _nifty_opts(175.0),
                    "nifty_5m_signal": sig,
                    "nifty_pdh_signal": None,
                    "nifty_signal": sig,
                },
                now_override=t0 + timedelta(minutes=2),
            )
            pos2 = pe.get_state()["positions"][0]
            self.assertEqual(pos2["sl_spot"], 25700.0)

    def test_cutoffs_closed_and_stale_signals_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            opts = _nifty_opts(150.0)

            # 1) PDH signal at 13:35 (>13:30 cutoff) -> ignored
            t_pdh_late = datetime(2026, 12, 28, 13, 35, tzinfo=IST)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": opts,
                    "nifty_pdh_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(t_pdh_late.timestamp()),
                        "entry": 25700.0,
                        "sl": 25650.0,
                        "target": 25800.0,
                    },
                    "nifty_5m_signal": None,
                    "nifty_signal": None,
                },
                now_override=t_pdh_late + timedelta(seconds=5),
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

            # 2) Closed outcome="TARGET" ignored
            t_closed = datetime(2026, 12, 28, 11, 0, tzinfo=IST)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25750.0,
                    "nifty_options": opts,
                    "nifty_5m_signal": {
                        "side": "LONG",
                        "outcome": "TARGET",
                        "entry_time": int((t_closed - timedelta(seconds=30)).timestamp()),
                        "entry": 25700.0,
                        "sl": 25670.0,
                        "target": 25760.0,
                    },
                },
                now_override=t_closed,
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

            # 3) Stale (>360s old) ACTIVE signal ignored
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": opts,
                    "nifty_5m_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(datetime(2026, 12, 28, 10, 0, tzinfo=IST).timestamp()),
                        "entry": 25700.0,
                        "sl": 25670.0,
                        "target": 25760.0,
                    },
                },
                now_override=datetime(2026, 12, 28, 10, 10, tzinfo=IST),
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

            # 4) No entry after 15:15 square-off
            t_late = datetime(2026, 12, 28, 15, 16, tzinfo=IST)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": opts,
                    "nifty_5m_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int((t_late - timedelta(minutes=2)).timestamp()),
                        "entry": 25700.0,
                        "sl": 25670.0,
                        "target": 25760.0,
                    },
                },
                now_override=t_late,
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)
            self.assertEqual(pe.get_state()["summary"]["closed_trades"], 0)

    def test_multiple_fresh_5m_signals_and_anti_reentry_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            opts = _nifty_opts(150.0)
            t0 = datetime(2026, 12, 28, 10, 0, tzinfo=IST)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": opts,
                    "nifty_5m_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(t0.timestamp()),
                        "entry": 25700.0,
                        "sl": 25670.0,
                        "target": 25760.0,
                    },
                },
                now_override=t0 + timedelta(seconds=30),
            )
            st1 = pe.get_state()
            self.assertEqual(st1["summary"]["open_positions"], 1)
            pe.exit_position(st1["positions"][0]["id"])
            with pe._conn() as con:
                con.execute(
                    "UPDATE paper_trades SET exit_time = ?",
                    ((t0 + timedelta(seconds=40)).strftime("%Y-%m-%d %H:%M:%S"),),
                )
                con.commit()

            # 10s after exit -> blocked by 300s anti-reentry cooldown
            t_soon = t0 + timedelta(seconds=50)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": opts,
                    "nifty_5m_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(t_soon.timestamp()),
                        "entry": 25700.0,
                        "sl": 25670.0,
                        "target": 25760.0,
                    },
                },
                now_override=t_soon,
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

            # 15m later with distinct fresh signal -> MUST enter!
            t_next = t0 + timedelta(minutes=15)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25720.0,
                    "nifty_options": opts,
                    "nifty_5m_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(t_next.timestamp()),
                        "entry": 25720.0,
                        "sl": 25690.0,
                        "target": 25780.0,
                    },
                },
                now_override=t_next + timedelta(seconds=20),
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 1)
            self.assertEqual(pe.get_state()["summary"]["closed_trades"], 1)

    def test_live_and_sim_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            live_pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            sim_pe = PaperTradingEngine(Path(td) / "sim.db", db_mode="simulation")
            t0 = datetime(2026, 12, 28, 10, 0, tzinfo=IST)
            sim_feed = {
                "mode": "simulation",
                "market_open": True,
                "nifty_ltp": 25700.0,
                "nifty_options": _nifty_opts(150.0),
                "nifty_5m_signal": {
                    "side": "LONG",
                    "outcome": "ACTIVE",
                    "entry_time": int(t0.timestamp()),
                    "entry": 25700.0,
                    "sl": 25670.0,
                    "target": 25760.0,
                },
            }
            live_pe.step(sim_feed, now_override=t0)
            self.assertEqual(live_pe.get_state()["summary"]["open_positions"], 0)
            sim_pe.step(sim_feed, now_override=t0)
            self.assertEqual(sim_pe.get_state()["summary"]["open_positions"], 1)

    def test_equity_does_not_double_count_entry_charges(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            pe.update_account_settings("nifty_pdh_50", {"slippage_pct": 0.0, "include_charges": True})
            t0 = datetime(2026, 12, 28, 10, 0, tzinfo=IST)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": _nifty_opts(150.0),
                    "nifty_pdh_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(t0.timestamp()),
                        "entry": 25700.0,
                        "sl": 25650.0,
                        "target": 25800.0,
                    },
                },
                now_override=t0,
            )
            st = pe.get_state()
            acc = [a for a in st["accounts"] if a["account_id"] == "nifty_pdh_50"][0]
            pos = [p for p in st["positions"] if p["account_id"] == "nifty_pdh_50"][0]
            expected_equity = round(100000.0 - pos["entry_charges"], 2)
            self.assertEqual(acc["equity"], expected_equity)

    def test_stats_computed_over_all_trades_beyond_200(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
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
                                  20,20,40,?, ?, 1.0,'Target (Spot)','test','live')
                        """,
                        (pnl + 40.0, pnl),
                    )
                con.commit()
            st = pe.get_state()
            acc = [a for a in st["accounts"] if a["account_id"] == "nifty_signal"][0]
            self.assertEqual(len(st["trades"]), 200)
            self.assertEqual(st["summary"]["closed_trades"], 250)
            self.assertEqual(acc["closed_count"], 250)
            self.assertEqual(acc["realized_pnl"], 10000.0)
            self.assertEqual(acc["win_rate"], 60.0)
            self.assertEqual(acc["total_charges"], 10000.0)

    def test_update_settings_accepts_pdh_pts_and_tsl(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            st = pe.update_account_settings(
                "nifty_pdh_75",
                {"spot_sl_pct": 85.0, "spot_target_pct": 170.0, "trailing_sl": True},
            )
            acc = [a for a in st["accounts"] if a["account_id"] == "nifty_pdh_75"][0]
            self.assertEqual(acc["spot_sl_pct"], 85.0)
            self.assertEqual(acc["spot_target_pct"], 170.0)
            self.assertTrue(acc["trailing_sl"])

    def test_spot_tracked_progress_pct_and_terminal3_fast_snapshot(self) -> None:
        from app.market_simulator import MarketSimulator
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 28, 10, 0, tzinfo=IST)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": _nifty_opts(150.0),
                    "nifty_pdh_signal": {
                        "side": "LONG",
                        "outcome": "ACTIVE",
                        "entry_time": int(t0.timestamp()),
                        "entry": 25700.0,
                        "sl": 25650.0,
                        "target": 25800.0,
                    },
                },
                now_override=t0,
            )
            st_mid = pe.get_state(feed_meta={"nifty_ltp": 25725.0})
            pos_50 = [p for p in st_mid["positions"] if p["account_id"] == "nifty_pdh_50"][0]
            self.assertEqual(pos_50["progress_pct"], 50.0)
            st_hi = pe.get_state(feed_meta={"nifty_ltp": 25800.0})
            pos_100 = [p for p in st_hi["positions"] if p["account_id"] == "nifty_pdh_50"][0]
            self.assertEqual(pos_100["progress_pct"], 100.0)

        sim = MarketSimulator()
        snap3 = sim.get_snapshot(terminal="3")
        self.assertEqual(snap3["terminal"], "3")
        self.assertIn("indices_header", snap3)
        self.assertNotIn("nifty_index", snap3)
        self.assertNotIn("gainers", snap3)

    def test_stale_ws_feed_pauses_entries_and_sl_exits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            sig = {
                "side": "LONG",
                "outcome": "ACTIVE",
                "entry_time": int(t0.timestamp()),
                "entry": 25700.0,
                "sl": 25650.0,
                "target": 25800.0,
            }
            # Stale feed -> MUST NOT open new position
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "feed_stale": True,
                    "feed_age_sec": 30.0,
                    "nifty_ltp": 25700.0,
                    "nifty_options": _nifty_opts(150.0),
                    "nifty_pdh_signal": sig,
                },
                now_override=t0,
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)
            self.assertTrue(any(ev["event_type"] == "STALE_FEED" for ev in pe.get_state()["events"]))

            # Fresh feed -> opens normally
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "feed_stale": False,
                    "nifty_ltp": 25700.0,
                    "nifty_options": _nifty_opts(150.0),
                    "nifty_pdh_signal": sig,
                },
                now_override=t0 + timedelta(seconds=5),
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 2)

            # Stale feed with crashing price -> MUST NOT trigger false SL exit while WS is dead
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "feed_stale": True,
                    "feed_age_sec": 25.0,
                    "nifty_ltp": 25500.0,
                    "nifty_options": _nifty_opts(50.0),
                },
                now_override=t0 + timedelta(seconds=30),
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 2)

    def test_nse_holidays_overnight_label_sim_strikes_and_proxy_guard(self) -> None:
        from app.config import is_remote_or_proxied
        from app.holidays import is_nse_holiday, is_nse_market_open
        from app.market_simulator import MarketSimulator

        self.assertTrue(is_nse_holiday(datetime(2026, 12, 25, 10, 0, tzinfo=IST)))
        self.assertFalse(is_nse_market_open(datetime(2026, 12, 25, 10, 0, tzinfo=IST)))
        self.assertTrue(is_nse_holiday(datetime(2027, 1, 26, 10, 0, tzinfo=IST)))
        self.assertTrue(is_nse_holiday(datetime(2027, 10, 29, 10, 0, tzinfo=IST)))
        self.assertTrue(is_nse_market_open(datetime(2026, 12, 29, 12, 0, tzinfo=IST)))

        # Proxy / remote Host guard (local Desktop App allowed; Nginx/domain blocked without auth)
        self.assertFalse(is_remote_or_proxied({"host": "127.0.0.1:8001"}, "127.0.0.1"))
        self.assertFalse(is_remote_or_proxied({"host": "localhost:8001"}, "127.0.0.1"))
        self.assertTrue(is_remote_or_proxied({"host": "127.0.0.1:8001", "x-forwarded-for": "1.2.3.4"}, "127.0.0.1"))
        self.assertTrue(is_remote_or_proxied({"host": "trade.example.com"}, "127.0.0.1"))

        # Simulation populates +/-5 strikes around ATM so shifted positions keep updating
        sim = MarketSimulator()
        feed = sim.get_paper_feed()
        nifty_contracts = [k for k in feed["stock_options"] if k.startswith("CONTRACT:NIFTY ")]
        self.assertGreaterEqual(len(nifty_contracts), 22)

        # Past-day carry uses explicit Missed 15:15 (Overnight) reason
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t_prev = datetime(2026, 12, 28, 10, 0, tzinfo=IST)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": _nifty_opts(150.0),
                    "nifty_pdh_signal": {
                        "side": "LONG", "outcome": "ACTIVE", "entry_time": int(t_prev.timestamp()),
                        "entry": 25700.0, "sl": 25650.0, "target": 25800.0,
                    },
                },
                now_override=t_prev,
            )
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25710.0,
                    "nifty_options": _nifty_opts(155.0),
                },
                now_override=datetime(2026, 12, 29, 9, 16, tzinfo=IST),
            )
            st = pe.get_state()
            self.assertEqual(st["summary"]["open_positions"], 0)
            self.assertEqual(st["trades"][0]["exit_reason"], "Missed 15:15 (Overnight)")
            self.assertTrue(any(ev["event_type"] == "OVERNIGHT" for ev in st["events"]))

    def test_claude_stress_test_regressions(self) -> None:
        from app.config import is_cross_site_mutation

        # 1) Expiry rollover mismatch must NEVER resolve old week contract to next week's price
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": {
                        "CE": {"contract_name": "NIFTY 30DEC2026 25700 CE", "strike": 25700.0, "option_type": "CE", "ltp": 20.0, "lot_size": 65}
                    },
                    "nifty_pdh_signal": {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25650.0, "target": 25800.0},
                },
                now_override=t0,
            )
            self.assertEqual(pe.get_open_contract_names(), ["NIFTY 30DEC2026 25700 CE"])
            # Next week's same strike trades at ₹220 -> MUST NOT match old week's position!
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25705.0,
                    "nifty_options": {
                        "CE": {"contract_name": "NIFTY 06JAN2027 25700 CE", "strike": 25700.0, "option_type": "CE", "ltp": 220.0, "lot_size": 65}
                    },
                },
                now_override=t0 + timedelta(seconds=10),
            )
            p50 = [p for p in pe.get_state()["positions"] if p["account_id"] == "nifty_pdh_50"][0]
            self.assertLess(p50["current_ltp"], 30.0)

        # 2) User-saved TSL OFF & custom cutoff MUST survive restart (no overwrite on _init_db)
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "live.db"
            pe1 = PaperTradingEngine(dbp, db_mode="live")
            pe1.update_account_settings("nifty_signal", {"trailing_sl": False, "entry_cutoff_time": "11:00"})
            pe2 = PaperTradingEngine(dbp, db_mode="live")
            acc = [a for a in pe2.get_state()["accounts"] if a["account_id"] == "nifty_signal"][0]
            self.assertFalse(acc["trailing_sl"])
            self.assertEqual(acc["entry_cutoff_time"], "11:00")

        # 3) Late entry already past SL/Target skipped + missing ATM quote logs SKIP
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            # Spot 25600 already below LONG SL 25650 -> SKIPPED
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25600.0,
                    "nifty_options": _nifty_opts(150.0),
                    "nifty_pdh_signal": {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25650.0, "target": 25800.0},
                },
                now_override=t0,
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)
            self.assertTrue(any("Late entry skipped" in e["message"] for e in pe.get_state()["events"]))

            # Valid spot but missing CE quote -> logs SKIP
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": {},
                    "nifty_5m_signal": {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25660.0, "target": 25780.0},
                },
                now_override=t0 + timedelta(seconds=5),
            )
            self.assertTrue(any("Missing live ATM CE" in e["message"] for e in pe.get_state()["events"]))

        # 4) Stale feed MUST NOT advance Trailing SL
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": _nifty_opts(150.0),
                    "nifty_5m_signal": {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25660.0, "target": 25780.0},
                },
                now_override=t0,
            )
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "feed_stale": True,
                    "feed_age_sec": 30.0,
                    "nifty_ltp": 25760.0,
                    "nifty_options": _nifty_opts(190.0),
                },
                now_override=t0 + timedelta(seconds=10),
            )
            self.assertEqual(pe.get_state()["positions"][0]["sl_spot"], 25660.0)

        # 5) Reset capital Infinity/NaN rejected + Daily Loss Kill-Switch closes open losing position
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            with self.assertRaises(ValueError):
                pe.reset_account("nifty_signal", float("inf"))
            with self.assertRaises(ValueError):
                pe.reset_account("nifty_signal", float("nan"))

            pe.update_account_settings("nifty_signal", {"daily_loss_limit": 500.0})
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25700.0,
                    "nifty_options": _nifty_opts(150.0),
                    "nifty_5m_signal": {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25600.0, "target": 25900.0},
                },
                now_override=t0,
            )
            # Option drops 150 -> 130 (-₹1,300 > -₹500 limit, spot still inside SL/Tgt) -> kill-switch MUST close!
            pe.step(
                {
                    "mode": "live",
                    "market_open": True,
                    "nifty_ltp": 25680.0,
                    "nifty_options": _nifty_opts(130.0),
                },
                now_override=t0 + timedelta(seconds=10),
            )
            st = pe.get_state()
            self.assertEqual(st["summary"]["open_positions"], 0)
            self.assertEqual(st["trades"][0]["exit_reason"], "Daily Loss Kill-Switch")

        # 6) Cross-site mutation CSRF guard
        self.assertTrue(is_cross_site_mutation("POST", "/api/paper/square-off-all", {"host": "127.0.0.1:8001", "origin": "https://evil.example"}))
        self.assertTrue(is_cross_site_mutation("POST", "/api/settings", {"host": "127.0.0.1:8001", "sec-fetch-site": "cross-site"}))
        self.assertFalse(is_cross_site_mutation("POST", "/api/paper/square-off-all", {"host": "127.0.0.1:8001", "origin": "http://127.0.0.1:8001"}))
        self.assertFalse(is_cross_site_mutation("POST", "/api/paper/square-off-all", {"host": "127.0.0.1:8001"}))

    def test_claude_four_edge_cases(self) -> None:
        # 1) Signal arriving during 300s cooldown must NOT be permanently burned
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            sig1 = {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25660.0, "target": 25780.0}
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0), "nifty_5m_signal": sig1}, now_override=t0)
            pe.exit_position(pe.get_state()["positions"][0]["id"])
            with pe._conn() as con:
                con.execute("UPDATE paper_trades SET exit_time = ?", ((t0 + timedelta(seconds=10)).strftime("%Y-%m-%d %H:%M:%S"),))
                con.commit()
            # New signal arrives inside 300s cooldown (at +60s) -> skipped temporarily
            t_sig2 = t0 + timedelta(seconds=60)
            sig2 = {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t_sig2.timestamp()), "entry": 25700.0, "sl": 25660.0, "target": 25780.0}
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0), "nifty_5m_signal": sig2}, now_override=t_sig2)
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)
            # After 300s cooldown ends (at +320s, still inside 420s signal freshness!) -> MUST enter!
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0), "nifty_5m_signal": sig2}, now_override=t0 + timedelta(seconds=320))
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 1)

        # 2) Kill-switch triggered during stale feed MUST close open position once feed turns fresh
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            pe.update_account_settings("nifty_signal", {"daily_loss_limit": 500.0})
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0), "nifty_5m_signal": {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25600.0, "target": 25900.0}}, now_override=t0)
            # Price drops to 130 (-₹1,300) first while fresh (no, simulate realized loss or stale after update):
            with pe._conn() as con:
                con.execute("UPDATE paper_positions SET current_ltp = 130.0 WHERE account_id = 'nifty_signal'")
                con.commit()
            # Trigger kill-switch while feed_stale=True -> marks kill_switched_date, leaves open until fresh
            pe.step({"mode": "live", "market_open": True, "feed_stale": True, "feed_age_sec": 30.0, "nifty_ltp": 25680.0, "nifty_options": _nifty_opts(130.0)}, now_override=t0 + timedelta(seconds=10))
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 1)
            # Feed recovers (feed_stale=False) -> MUST immediately close remaining kill-switched position!
            pe.step({"mode": "live", "market_open": True, "feed_stale": False, "nifty_ltp": 25680.0, "nifty_options": _nifty_opts(130.0)}, now_override=t0 + timedelta(seconds=20))
            st = pe.get_state()
            self.assertEqual(st["summary"]["open_positions"], 0)
            self.assertEqual(st["trades"][0]["exit_reason"], "Daily Loss Kill-Switch")

        # 4) Late-entry skipped signal stays permanently consumed even if spot bounces back inside 420s
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            sig = {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25660.0, "target": 25780.0}
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25650.0, "nifty_options": _nifty_opts(150.0), "nifty_5m_signal": sig}, now_override=t0)
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)
            # Spot bounces back to 25700 within 60s -> MUST STILL NOT enter broken signal!
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0), "nifty_5m_signal": sig}, now_override=t0 + timedelta(seconds=60))
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

    def test_config_exposes_app_host(self) -> None:
        from app.config import get_settings
        cfg = get_settings()
        self.assertIn("APP_HOST", cfg)
        self.assertTrue(bool(cfg["APP_HOST"]))


if __name__ == "__main__":
    unittest.main()
