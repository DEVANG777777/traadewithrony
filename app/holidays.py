"""Official NSE India Equity & Equity Derivatives (F&O) trading holiday calendar (2026-2027).

Sources:
- NSE India official circular (2026): https://www.nseindia.com/
- NSE India official circular (2027): https://www.nseindia.in/
"""

from __future__ import annotations

from datetime import datetime
from typing import FrozenSet

# Weekday trading closures (YYYY-MM-DD, IST)
NSE_HOLIDAYS: FrozenSet[str] = frozenset({
    # 2026 NSE Equity & F&O weekday holidays
    "2026-01-26",  # Republic Day
    "2026-03-03",  # Holi
    "2026-03-26",  # Shri Ram Navami
    "2026-03-31",  # Shri Mahavir Jayanti
    "2026-04-03",  # Good Friday
    "2026-04-14",  # Dr. Baba Saheb Ambedkar Jayanti
    "2026-05-01",  # Maharashtra Day
    "2026-05-28",  # Bakri Id
    "2026-06-26",  # Muharram
    "2026-09-14",  # Ganesh Chaturthi
    "2026-10-02",  # Mahatma Gandhi Jayanti
    "2026-10-20",  # Dussehra
    "2026-11-10",  # Diwali-Balipratipada
    "2026-11-24",  # Prakash Gurpurb Sri Guru Nanak Dev
    "2026-12-25",  # Christmas
    # 2027 NSE Equity & F&O weekday holidays
    "2027-01-26",  # Republic Day
    "2027-03-10",  # Id-Ul-Fitr (Ramadan Eid)
    "2027-03-22",  # Holi
    "2027-03-26",  # Good Friday
    "2027-04-14",  # Dr. Baba Saheb Ambedkar Jayanti
    "2027-04-15",  # Shri Ram Navami
    "2027-04-19",  # Shri Mahavir Jayanti
    "2027-05-17",  # Bakri Id
    "2027-06-16",  # Muharram
    "2027-10-29",  # Diwali Laxmi Pujan (regular session closed; Muhurat session separate)
})


def is_nse_holiday(now_ist: datetime) -> bool:
    """Return True if the given IST date is an official NSE weekday holiday."""
    return now_ist.date().isoformat() in NSE_HOLIDAYS


def is_nse_trading_day(now_ist: datetime) -> bool:
    """Return True on Monday-Friday excluding official NSE trading holidays."""
    return now_ist.weekday() < 5 and not is_nse_holiday(now_ist)


def is_nse_market_open(now_ist: datetime) -> bool:
    """Return True during regular NSE trading hours (09:15-15:30 IST) on non-holiday weekdays."""
    return is_nse_trading_day(now_ist) and (9, 15) <= (now_ist.hour, now_ist.minute) <= (15, 30)
