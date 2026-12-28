"""Unit tests for the Strategy Backtest engine (Nifty 1m/3m/5m & Stock ★)."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from app.backtest import simulate_nifty_candles, simulate_stock_915_multiday

IST = timezone(timedelta(hours=5, minutes=30))


class BacktestEngineTests(unittest.TestCase):
    def test_nifty_simulation_charges_and_trailing_sl(self) -> None:
        base = datetime(2026, 12, 28, 9, 15, tzinfo=IST)
        candles = []
        # 25 flat candles slightly below 1000 so EMA9 settles ~998
        for i in range(25):
            candles.append({
                "time": int((base + timedelta(minutes=i)).timestamp()),
                "open": 999.0,
                "high": 1000.0,
                "low": 997.0,
                "close": 998.0,
                "volume": 1000,
            })
        # Breakout green candle crossing EMA9 from below to above with volume spike
        candles.append({
            "time": int((base + timedelta(minutes=25)).timestamp()),
            "open": 997.0,
            "high": 1012.0,
            "low": 996.0,
            "close": 1010.0,
            "volume": 9000,
        })
        # Next candle reaches +1R (entry=1010, sl=991 -> risk=19 -> +1R=1029), then drops to entry 1010
        candles.append({
            "time": int((base + timedelta(minutes=26)).timestamp()),
            "open": 1010.0,
            "high": 1031.0,
            "low": 1008.0,
            "close": 1012.0,
            "volume": 2000,
        })
        candles.append({
            "time": int((base + timedelta(minutes=27)).timestamp()),
            "open": 1012.0,
            "high": 1013.0,
            "low": 1009.0,
            "close": 1010.0,
            "volume": 1500,
        })
        res_tsl = simulate_nifty_candles(
            candles, "1m", use_oi_filter=False, trailing_sl=True, include_charges=True, slippage_pct=0.0, lot_size=65
        )
        self.assertGreaterEqual(res_tsl["summary"]["total_trades"], 1)
        tr = res_tsl["trades"][0]
        self.assertEqual(tr["exit_reason"], "Breakeven SL")
        self.assertEqual(tr["pts"], 0.0)
        self.assertAlmostEqual(tr["gross_pnl"] - tr["charges"], tr["net_pnl"], places=2)

    def test_stock_915_multiday_backtest(self) -> None:
        day1 = datetime(2026, 12, 24, 9, 15, tzinfo=IST)
        day2 = datetime(2026, 12, 28, 9, 15, tzinfo=IST)
        candles = [
            {
                "time": int((day1 + timedelta(minutes=5 * i)).timestamp()),
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0 + (i * 0.05),
                "volume": 1000,
            }
            for i in range(40)
        ]
        # Day 2 09:15 bar touches 9EMA & breaks out with huge volume
        candles.append({
            "time": int(day2.timestamp()),
            "open": 101.5,
            "high": 103.0,
            "low": 101.0,
            "close": 102.5,
            "volume": 5000,
        })
        # Subsequent bars hit +1.5% target (102.5 * 1.015 = 104.04)
        for i in range(1, 10):
            candles.append({
                "time": int((day2 + timedelta(minutes=5 * i)).timestamp()),
                "open": 102.5,
                "high": 105.0 if i == 3 else 103.2,
                "low": 102.2,
                "close": 104.5 if i == 3 else 103.0,
                "volume": 1500,
            })
        res = simulate_stock_915_multiday(
            {"TCS": candles}, capital_per_trade=50000.0, sl_pct=0.75, target_pct=1.5, trailing_sl=True, include_charges=True, slippage_pct=0.0
        )
        self.assertEqual(res["summary"]["total_trades"], 1)
        self.assertEqual(res["trades"][0]["exit_reason"], "Target")
        self.assertGreater(res["summary"]["net_pnl"], 0.0)


if __name__ == "__main__":
    unittest.main()
