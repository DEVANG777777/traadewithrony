"""Unified market data engine switching cleanly between SmartAPI Live and 1s Simulation."""

from __future__ import annotations

import logging
import threading
from typing import Dict, Tuple

from app.config import has_smartapi_credentials
from app.market_simulator import MarketSimulator
from app.smartapi_client import SmartAPILiveClient

logger = logging.getLogger("tradewithrony.engine")


class MarketEngine:
    """Facade managing active market source (Live SmartAPI or 1s Simulator)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.simulator = MarketSimulator()
        self.live_client = SmartAPILiveClient()
        self.active_mode = "simulation"
        self.status_message = "Running in 1s Live Simulation Mode (add Angel One SmartAPI keys anytime)"
        self.initialize_mode()

    def initialize_mode(self) -> Tuple[str, str]:
        with self._lock:
            if has_smartapi_credentials():
                ok, msg = self.live_client.start()
                if ok:
                    self.active_mode = "live"
                    self.status_message = msg
                    return self.active_mode, self.status_message
                self.active_mode = "simulation"
                self.status_message = f"Fallback to 1s Simulation ({msg})"
                logger.warning("SmartAPI live login failed — falling back to SIMULATION mode: %s", msg)
                return self.active_mode, self.status_message
            self.live_client.stop()
            self.active_mode = "simulation"
            self.status_message = "Running in 1s Live Simulation Mode (add Angel One SmartAPI keys anytime)"
            return self.active_mode, self.status_message

    def tick(self) -> None:
        if self.active_mode == "simulation":
            self.simulator.tick()

    def get_snapshot(
        self,
        index_name: str = "Nifty",
        symbol: str = "RELIANCE",
        side: str = "gainer",
        spot_tf: str = "5m",
        opt_tf: str = "5m",
        spot_candle_type: str = "candles",
        opt_candle_type: str = "candles",
        spot_indicators: list[str] | None = None,
        opt_indicators: list[str] | None = None,
        terminal: str = "all",
        nifty_tf: str = "1m",
        nifty_candle_type: str = "candles",
        nifty_indicators: list[str] | None = None,
        nifty_opt_tf: str = "1m",
        nifty_opt_candle_type: str = "candles",
        nifty_opt_indicators: list[str] | None = None,
        nifty_view_dir: str = "auto",
        nifty_view_target: float = 0.0,
    ) -> Dict:
        kwargs = {
            "index_name": index_name,
            "symbol": symbol,
            "side": side,
            "spot_tf": spot_tf,
            "opt_tf": opt_tf,
            "spot_candle_type": spot_candle_type,
            "opt_candle_type": opt_candle_type,
            "spot_indicators": spot_indicators,
            "opt_indicators": opt_indicators,
            "terminal": terminal,
            "nifty_tf": nifty_tf,
            "nifty_candle_type": nifty_candle_type,
            "nifty_indicators": nifty_indicators,
            "nifty_opt_tf": nifty_opt_tf,
            "nifty_opt_candle_type": nifty_opt_candle_type,
            "nifty_opt_indicators": nifty_opt_indicators,
            "nifty_view_dir": nifty_view_dir,
            "nifty_view_target": nifty_view_target,
        }
        if self.active_mode == "live":
            snap = self.live_client.get_snapshot(**kwargs)
            if not self.live_client._ws_open:
                snap["stale_ws"] = True
        else:
            snap = self.simulator.get_snapshot(**kwargs)
        snap["status_message"] = self.status_message
        return snap

    def get_paper_feed(self) -> Dict:
        """Read-only in-memory snapshot for Paper Trading Auto-Bot (zero broker/REST calls)."""
        if self.active_mode == "live":
            return self.live_client.get_paper_feed()
        return self.simulator.get_paper_feed()

    def build_today_nifty_itm_option_trades(self, auto_sq_hhmm: Tuple[int, int] = (15, 15)) -> Tuple[str, list]:
        """Resolve today's Nifty 1m signals onto matching ITM option 1m candles (SL low, 1:1.5 RR)."""
        if self.active_mode == "live":
            return self.live_client.build_today_nifty_itm_option_trades(auto_sq_hhmm=auto_sq_hhmm)
        return self.simulator.build_today_nifty_itm_option_trades(auto_sq_hhmm=auto_sq_hhmm)


engine = MarketEngine()
