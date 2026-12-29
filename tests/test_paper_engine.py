"""Automated unit tests for restored original 3 strategies (A: T1 Nifty, B: Stock ★, C: Stock ★★) & all regressions."""

from __future__ import annotations

import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import is_cross_site_mutation, is_remote_or_proxied
from app.holidays import is_nse_holiday, is_nse_market_open
from app.indicators import evaluate_915_strategy
from app.market_simulator import MarketSimulator
from app.paper_engine import PaperTradingEngine

IST = timezone(timedelta(hours=5, minutes=30))


def _nifty_opts(ce_ltp: float = 150.0, pe_ltp: float = 140.0, strike: float = 25700.0, exp: str = "30DEC2026") -> dict:
    pfx = f"NIFTY {exp} " if exp else "NIFTY "
    return {
        "CE": {"contract_name": f"{pfx}{int(strike)} CE", "strike": strike, "option_type": "CE", "ltp": ce_ltp, "lot_size": 65},
        "PE": {"contract_name": f"{pfx}{int(strike)} PE", "strike": strike, "option_type": "PE", "ltp": pe_ltp, "lot_size": 65},
    }


class PaperEngineOriginalThreeTests(unittest.TestCase):
    def test_exactly_original_three_accounts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            st = pe.get_state()
            accs = st["accounts"]
            self.assertEqual([a["account_id"] for a in accs], ["nifty_signal", "stock_star", "stock_dstar"])
            self.assertEqual([a["short_label"] for a in accs], ["T1 Nifty", "Stock ★", "Stock ★★"])
            self.assertEqual([a["entry_cutoff_time"] for a in accs], ["15:00", "10:30", "10:30"])
            self.assertEqual(st["summary"]["total_starting"], 300000.0)

    def test_stock_star_and_dstar_upgrade_no_double_buy_and_cutoff(self) -> None:
        base_prev = datetime(2026, 12, 24, 9, 15, tzinfo=IST)
        prev_day = [
            {"time": int((base_prev + timedelta(minutes=i * 5)).timestamp()), "open": 100.0, "high": 101.0, "low": 99.5, "close": 100.5, "volume": 1000}
            for i in range(12)
        ]
        today_bar = {"time": int(datetime(2026, 12, 29, 9, 15, tzinfo=IST).timestamp()), "open": 100.2, "high": 104.0, "low": 99.8, "close": 103.5, "volume": 5000}
        self.assertEqual(evaluate_915_strategy(prev_day + [today_bar], side="gainer")["first_date_iso"], "2026-12-29")

        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t_late = datetime(2026, 12, 29, 12, 0, tzinfo=IST)
            # After 10:30 cutoff -> no 9:15 stock trade
            pe.step(
                {
                    "mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": {},
                    "stock_ltps": {"TCS": 4000.0}, "stock_options": {},
                    "stock_matches": [{"symbol": "TCS", "side": "gainer", "stars": 2, "ltp": 4000.0}],
                },
                now_override=t_late,
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

            # At 09:25: first ★ -> only stock_star opens
            t0 = datetime(2026, 12, 29, 9, 25, tzinfo=IST)
            pe.step(
                {
                    "mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": {},
                    "stock_ltps": {"TCS": 4000.0}, "stock_options": {},
                    "stock_matches": [{"symbol": "TCS", "side": "gainer", "stars": 1, "ltp": 4000.0}],
                },
                now_override=t0,
            )
            self.assertEqual([p["account_id"] for p in pe.get_state()["positions"]], ["stock_star"])

            # Upgrades to ★★ -> stock_dstar opens ONCE; stock_star does NOT double buy!
            pe.step(
                {
                    "mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": {},
                    "stock_ltps": {"TCS": 4000.0}, "stock_options": {},
                    "stock_matches": [{"symbol": "TCS", "side": "gainer", "stars": 2, "ltp": 4000.0}],
                },
                now_override=t0 + timedelta(seconds=5),
            )
            self.assertEqual(sorted(p["account_id"] for p in pe.get_state()["positions"]), ["stock_dstar", "stock_star"])

            # PDH signal is completely ignored now that PDH strategies are stopped
            pe.step(
                {
                    "mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0),
                    "nifty_pdh_signal": {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25650.0, "target": 25800.0},
                },
                now_override=t0 + timedelta(seconds=10),
            )
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 2)

    def test_nifty_signal_tsl_expiry_match_and_cutoffs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            sig = {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25660.0, "target": 25780.0}

            # Closed outcome ignored
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0), "nifty_signal": {**sig, "outcome": "TARGET"}}, now_override=t0)
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

            # Valid fresh signal enters
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(20.0, exp="30DEC2026"), "nifty_signal": sig}, now_override=t0 + timedelta(seconds=5))
            pos = pe.get_state()["positions"][0]
            self.assertEqual(pos["account_id"], "nifty_signal")
            self.assertEqual(pe.get_open_contract_names(), ["NIFTY 30DEC2026 25700 CE"])

            # Expiry rollover mismatch -> next week ₹220 must NOT overwrite ₹20 position!
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25705.0, "nifty_options": _nifty_opts(220.0, exp="06JAN2027")}, now_override=t0 + timedelta(seconds=15))
            self.assertLess(pe.get_state()["positions"][0]["current_ltp"], 30.0)

            # +1R move on spot locks breakeven SL on spot
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25745.0, "nifty_options": _nifty_opts(45.0, exp="30DEC2026")}, now_override=t0 + timedelta(seconds=25))
            self.assertEqual(pe.get_state()["positions"][0]["sl_spot"], 25700.0)

            # Progress bar uses spot levels
            st = pe.get_state(feed_meta={"nifty_ltp": 25740.0})
            self.assertEqual(st["positions"][0]["progress_pct"], 50.0)

    def test_cooldown_claim_late_skip_stale_and_kill_switch(self) -> None:
        # 1) Signal arriving in cooldown is NOT permanently burned
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            s1 = {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25660.0, "target": 25780.0}
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0), "nifty_signal": s1}, now_override=t0)
            pe.exit_position(pe.get_state()["positions"][0]["id"])
            with pe._conn() as con:
                con.execute("UPDATE paper_trades SET exit_time = ?", ((t0 + timedelta(seconds=10)).strftime("%Y-%m-%d %H:%M:%S"),))
                con.commit()
            t_s2 = t0 + timedelta(seconds=60)
            s2 = {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t_s2.timestamp()), "entry": 25700.0, "sl": 25660.0, "target": 25780.0}
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0), "nifty_signal": s2}, now_override=t_s2)
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0), "nifty_signal": s2}, now_override=t0 + timedelta(seconds=320))
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 1)

        # 2) Late skip stays permanently consumed even if spot bounces back
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            sig = {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25660.0, "target": 25780.0}
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25650.0, "nifty_options": _nifty_opts(150.0), "nifty_signal": sig}, now_override=t0)
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0), "nifty_signal": sig}, now_override=t0 + timedelta(seconds=60))
            self.assertEqual(pe.get_state()["summary"]["open_positions"], 0)

        # 3) Missing ATM quote logs SKIP
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": {}, "nifty_signal": {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25660.0, "target": 25780.0}}, now_override=t0)
            self.assertTrue(any("Missing live ATM CE" in e["message"] for e in pe.get_state()["events"]))

        # 4) Stale feed skips entries, SL/Tgt, TSL — and kill-switch closes once fresh
        with tempfile.TemporaryDirectory() as td:
            pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            pe.update_account_settings("nifty_signal", {"daily_loss_limit": 500.0})
            t0 = datetime(2026, 12, 29, 10, 0, tzinfo=IST)
            pe.step({"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0), "nifty_signal": {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25600.0, "target": 25900.0}}, now_override=t0)
            with pe._conn() as con:
                con.execute("UPDATE paper_positions SET current_ltp = 130.0 WHERE account_id = 'nifty_signal'")
                con.commit()
            pe.step({"mode": "live", "market_open": True, "feed_stale": True, "feed_age_sec": 30.0, "nifty_ltp": 25800.0, "nifty_options": _nifty_opts(130.0)}, now_override=t0 + timedelta(seconds=10))
            self.assertEqual(pe.get_state()["positions"][0]["sl_spot"], 25600.0)
            pe.step({"mode": "live", "market_open": True, "feed_stale": False, "nifty_ltp": 25680.0, "nifty_options": _nifty_opts(130.0)}, now_override=t0 + timedelta(seconds=20))
            st = pe.get_state()
            self.assertEqual(st["summary"]["open_positions"], 0)
            self.assertEqual(st["trades"][0]["exit_reason"], "Daily Loss Kill-Switch")

    def test_restart_settings_persist_race_stats_rounding_and_security(self) -> None:
        # 1) User toggles & custom settings survive restart
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "live.db"
            pe1 = PaperTradingEngine(dbp, db_mode="live")
            pe1.update_account_settings("nifty_signal", {"trailing_sl": False, "entry_cutoff_time": "11:00"})
            pe1.update_account_settings("stock_star", {"enabled": False})
            pe2 = PaperTradingEngine(dbp, db_mode="live")
            by_id = {a["account_id"]: a for a in pe2.get_state()["accounts"]}
            self.assertFalse(by_id["nifty_signal"]["trailing_sl"])
            self.assertEqual(by_id["nifty_signal"]["entry_cutoff_time"], "11:00")
            self.assertFalse(by_id["stock_star"]["enabled"])

        # 2) Live vs Sim isolation, equity exact rounding, stats >200, Infinity rejected
        with tempfile.TemporaryDirectory() as td:
            live_pe = PaperTradingEngine(Path(td) / "live.db", db_mode="live")
            sim_pe = PaperTradingEngine(Path(td) / "sim.db", db_mode="simulation")
            sim_feed = {"mode": "simulation", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": {}, "stock_ltps": {"TCS": 1000.0}, "stock_options": {}, "stock_matches": [{"symbol": "TCS", "side": "gainer", "stars": 1, "ltp": 1000.0}]}
            live_pe.step(sim_feed, now_override=datetime(2026, 12, 29, 9, 25, tzinfo=IST))
            self.assertEqual(live_pe.get_state()["summary"]["open_positions"], 0)
            sim_pe.step(sim_feed, now_override=datetime(2026, 12, 29, 9, 25, tzinfo=IST))
            self.assertEqual(sim_pe.get_state()["summary"]["open_positions"], 1)

            live_pe.update_account_settings("stock_star", {"slippage_pct": 0.0, "include_charges": True})
            live_pe.step({**sim_feed, "mode": "live"}, now_override=datetime(2026, 12, 29, 9, 25, tzinfo=IST))
            st = live_pe.get_state()
            acc = [a for a in st["accounts"] if a["account_id"] == "stock_star"][0]
            pos = [p for p in st["positions"] if p["account_id"] == "stock_star"][0]
            self.assertEqual(acc["equity"], round(100000.0 - pos["entry_charges"], 2))

            with self.assertRaises(ValueError):
                live_pe.reset_account("nifty_signal", float("inf"))

        # 3) 2-engine DB race test (0 duplicates)
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "race.db"
            e1 = PaperTradingEngine(dbp, "live")
            e2 = PaperTradingEngine(dbp, "live")
            t0 = datetime(2026, 12, 29, 9, 25, tzinfo=IST)
            feed = {"mode": "live", "market_open": True, "nifty_ltp": 25700.0, "nifty_options": _nifty_opts(150.0), "nifty_signal": {"side": "LONG", "outcome": "ACTIVE", "entry_time": int(t0.timestamp()), "entry": 25700.0, "sl": 25660.0, "target": 25780.0}}
            b = threading.Barrier(2)
            def go(eng):
                b.wait()
                eng.step(feed, now_override=t0)
            th1, th2 = threading.Thread(target=go, args=(e1,)), threading.Thread(target=go, args=(e2,))
            th1.start(); th2.start(); th1.join(); th2.join()
            self.assertEqual(e1.get_state()["summary"]["open_positions"], 1)

        # 4) Holidays, proxy guard, CSRF guard, sim +/-5 strikes, T3 fast snapshot
        self.assertTrue(is_nse_holiday(datetime(2026, 12, 25, 10, 0, tzinfo=IST)))
        self.assertFalse(is_nse_market_open(datetime(2026, 12, 25, 10, 0, tzinfo=IST)))
        self.assertTrue(is_nse_market_open(datetime(2026, 12, 29, 12, 0, tzinfo=IST)))
        self.assertFalse(is_remote_or_proxied({"host": "127.0.0.1:8001"}, "127.0.0.1"))
        self.assertTrue(is_remote_or_proxied({"host": "127.0.0.1:8001", "x-forwarded-for": "1.2.3.4"}, "127.0.0.1"))
        self.assertTrue(is_cross_site_mutation("POST", "/api/paper/square-off-all", {"host": "127.0.0.1:8001", "origin": "https://evil.example"}))
        sim = MarketSimulator()
        self.assertEqual(sim.get_snapshot(terminal="3")["terminal"], "3")
        self.assertGreaterEqual(len([k for k in sim.get_paper_feed()["stock_options"] if k.startswith("CONTRACT:NIFTY ")]), 22)


if __name__ == "__main__":
    unittest.main()
