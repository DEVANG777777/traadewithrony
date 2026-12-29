"""Application configuration, Angel One settings persistence, and full 41-Index NSE universe."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, List, TypedDict
from dotenv import load_dotenv, set_key

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = BASE_DIR / ".env"
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

if ENV_PATH.exists():
    load_dotenv(ENV_PATH, override=True)


class StockMeta(TypedDict):
    symbol: str
    price: float
    step: float


# Full 218 NSE F&O (OPTSTK) stock universe matching Angel One OpenAPIScripMaster.json
ALL_FNO_SYMBOLS: List[str] = [
    "360ONE", "ABB", "ABCAPITAL", "ACUTAAS", "ADANIENSOL", "ADANIENT", "ADANIGREEN", "ADANIPORTS",
    "ADANIPOWER", "ALKEM", "AMBER", "AMBUJACEM", "ANANDRATHI", "ANGELONE", "APARINDS", "APLAPOLLO",
    "APOLLOHOSP", "ASHOKLEY", "ASIANPAINT", "ASTRAL", "ATHERENERG", "AUBANK", "AUROPHARMA", "AXISBANK",
    "BAJAJ-AUTO", "BAJAJFINSV", "BAJFINANCE", "BANDHANBNK", "BANKBARODA", "BANKINDIA", "BDL", "BEL",
    "BHARATFORG", "BHARTIARTL", "BHEL", "BIOCON", "BLUESTARCO", "BOSCHLTD", "BPCL", "BRITANNIA",
    "BSE", "CAMS", "CANBK", "CDSL", "CGPOWER", "CHOLAFIN", "CIPLA", "COALINDIA",
    "COCHINSHIP", "COFORGE", "COLPAL", "CONCOR", "COROMANDEL", "CROMPTON", "CUB", "CUMMINSIND",
    "DABUR", "DATAPATTNS", "DELHIVERY", "DIVISLAB", "DIXON", "DLF", "DMART", "DRREDDY",
    "EICHERMOT", "ENRIN", "ETERNAL", "FEDERALBNK", "FORCEMOT", "FORTIS", "GAIL", "GLENMARK",
    "GMRAIRPORT", "GODFRYPHLP", "GODREJCP", "GODREJPROP", "GRASIM", "GVT&D", "HAL", "HAVELLS",
    "HCLTECH", "HDFCAMC", "HDFCBANK", "HDFCLIFE", "HEROMOTOCO", "HINDALCO", "HINDPETRO", "HINDUNILVR",
    "HINDZINC", "HYUNDAI", "ICICIBANK", "ICICIGI", "ICICILIFE", "IDEA", "IDFCFIRSTB", "INDHOTEL",
    "INDIANB", "INDIGO", "INDUSINDBK", "INDUSTOWER", "INFY", "INOXWIND", "IOC", "IRFC",
    "ITC", "JINDALSTEL", "JIOFIN", "JSWENERGY", "JSWSTEEL", "JUBLFOOD", "KALYANKJIL", "KARURVYSYA",
    "KAYNES", "KEI", "KFINTECH", "KOTAKBANK", "KPITTECH", "LAURUSLABS", "LICHSGFIN", "LICI",
    "LODHA", "LT", "LTF", "LTM", "LUPIN", "M&M", "MAHABANK", "MANAPPURAM",
    "MANKIND", "MARICO", "MARUTI", "MAXHEALTH", "MAZDOCK", "MCX", "MFSL", "MOTHERSON",
    "MOTILALOFS", "MPHASIS", "MUTHOOTFIN", "NAM-INDIA", "NATIONALUM", "NAUKRI", "NAVINFLUOR", "NBCC",
    "NESTLEIND", "NHPC", "NMDC", "NTPC", "NYKAA", "OBEROIRLTY", "OFSS", "OIL",
    "ONGC", "PAGEIND", "PATANJALI", "PAYTM", "PERSISTENT", "PETRONET", "PFC", "PGEL",
    "PHOENIXLTD", "PIDILITIND", "PIIND", "PNB", "PNBHOUSING", "POLICYBZR", "POLYCAB", "POWERGRID",
    "POWERINDIA", "PREMIERENE", "PRESTIGE", "RADICO", "RBLBANK", "RECLTD", "RELIANCE", "RVNL",
    "SAGILITY", "SAIL", "SBICARD", "SBILIFE", "SBIN", "SHREECEM", "SHRIRAMFIN", "SIEMENS",
    "SOLARINDS", "SONACOMS", "SRF", "SUNPHARMA", "SUPREMEIND", "SUZLON", "SWIGGY", "SYRMA",
    "TATACONSUM", "TATAELXSI", "TATAPOWER", "TATASTEEL", "TCS", "TECHM", "TIINDIA", "TITAN",
    "TMPV", "TORNTPHARM", "TRENT", "TVSMOTOR", "UJJIVANSFB", "ULTRACEMCO", "UNIONBANK", "UNITDSPR",
    "UNOMINDA", "UPL", "VBL", "VEDL", "VMM", "VOLTAS", "WAAREEENER", "WIPRO",
    "YESBANK", "ZYDUSLIFE",
]

FNO_SYMBOL_SET = frozenset(ALL_FNO_SYMBOLS)

_CONSTITUENTS_FILE = Path(__file__).resolve().parent / "index_constituents.json"
_LOADED_INDICES: Dict[str, List[str]] = {}
if _CONSTITUENTS_FILE.exists():
    try:
        _raw_idx = json.loads(_CONSTITUENTS_FILE.read_text(encoding="utf-8"))
        if isinstance(_raw_idx, dict):
            _LOADED_INDICES = {
                str(k): [str(s).strip() for s in v if str(s).strip()]
                for k, v in _raw_idx.items()
                if isinstance(v, list)
            }
    except Exception:
        _LOADED_INDICES = {}

_MOMENTUM_50_FALLBACK: List[str] = [
    "TRENT", "HAL", "BEL", "DIXON", "MAZDOCK", "COCHINSHIP", "RVNL",
    "SUZLON", "KPITTECH", "OIL", "KALYANKJIL", "PRESTIGE", "OFSS",
    "CDSL", "MCX", "BSE", "PERSISTENT", "COFORGE", "CGPOWER", "POLYCAB",
    "CUMMINSIND", "SOLARINDS", "APARINDS", "KAYNES", "PGEL", "WAAREEENER",
    "PREMIERENE", "BDL", "DATAPATTNS", "GVT&D", "M&M", "BHARTIARTL",
    "SUNPHARMA", "BAJAJ-AUTO", "TVSMOTOR", "VEDL", "HINDZINC", "PFC",
    "RECLTD", "INDIGO", "CHOLAFIN", "SIEMENS", "ABB", "POWERINDIA",
    "JSWENERGY", "LAURUSLABS", "HINDALCO", "ADANIPOWER", "SHRIRAMFIN", "FEDERALBNK",
]
_MOMENTUM_50_SYMBOLS: List[str] = _LOADED_INDICES.get("NIFTY500 MOMENTUM 50") or _MOMENTUM_50_FALLBACK

ALL_STOCK_SYMBOLS: List[str] = list(
    dict.fromkeys(list(ALL_FNO_SYMBOLS) + list(_MOMENTUM_50_SYMBOLS))
)

# Representative base prices/steps for simulation fallback (in Live Mode, Angel One quotes override all of these)
_BASE_PRICES: Dict[str, float] = {
    "RELIANCE": 1382.60, "TCS": 4120.15, "HDFCBANK": 857.25, "INFY": 1890.25, "ICICIBANK": 1285.50,
    "SBIN": 842.30, "LT": 3615.90, "BHARTIARTL": 1652.45, "AXISBANK": 1192.75, "KOTAKBANK": 1782.40,
    "ITC": 486.60, "SUNPHARMA": 1864.20, "BAJFINANCE": 7125.00, "MARUTI": 12140.00, "M&M": 2965.50,
    "HCLTECH": 1824.80, "WIPRO": 564.30, "NTPC": 398.40, "POWERGRID": 268.20, "TATASTEEL": 163.94,
    "ADANIPORTS": 1345.60, "TITAN": 4675.30, "ULTRACEMCO": 11420.00, "HINDUNILVR": 2485.00,
    "ASIANPAINT": 2532.60, "NESTLEIND": 1317.00, "BAJAJ-AUTO": 9480.00, "EICHERMOT": 4910.00,
    "HEROMOTOCO": 4685.00, "DRREDDY": 1245.00, "CIPLA": 1495.00, "APOLLOHOSP": 6980.00,
    "JSWSTEEL": 1321.20, "HINDALCO": 923.00, "GRASIM": 2645.00, "TECHM": 1712.50,
    "COALINDIA": 388.85, "ONGC": 224.31, "BPCL": 308.55, "BRITANNIA": 4920.00,
    "TATACONSUM": 968.50, "SBILIFE": 1856.00, "HDFCLIFE": 668.40, "SHRIRAMFIN": 2985.00,
    "TRENT": 3273.00, "BEL": 411.45, "HAL": 4425.00, "ETERNAL": 264.80, "INDIGO": 4380.00,
    "BAJAJFINSV": 1740.00, "ADANIENT": 2480.00, "JIOFIN": 312.00, "TMPV": 680.00,
}

def _infer_step(p: float) -> float:
    if p < 100: return 1.0
    if p < 250: return 2.5
    if p < 600: return 5.0
    if p < 1500: return 10.0
    if p < 3800: return 20.0
    if p < 8500: return 50.0
    return 100.0

STOCK_CATALOG: Dict[str, StockMeta] = {
    sym: {
        "symbol": sym,
        "price": _BASE_PRICES.get(sym, round(250.0 + (idx * 73 % 2800), 2)),
        "step": _infer_step(_BASE_PRICES.get(sym, 250.0 + (idx * 73 % 2800))),
    }
    for idx, sym in enumerate(ALL_STOCK_SYMBOLS)
}

# Active Index Definitions (User-selected 2 Indices)
INDEX_CONSTITUENTS: Dict[str, List[str]] = {
    "NIFTY F&O": list(ALL_FNO_SYMBOLS),
    "NIFTY500 MOMENTUM 50": list(_MOMENTUM_50_SYMBOLS),
}

# Keep every constituent valid in STOCK_CATALOG
for _idx_name, _syms in list(INDEX_CONSTITUENTS.items()):
    INDEX_CONSTITUENTS[_idx_name] = [s for s in dict.fromkeys(_syms) if s in STOCK_CATALOG]

INDEX_CATEGORY: Dict[str, str] = {
    "NIFTY F&O": "All F&O",
    "NIFTY500 MOMENTUM 50": "Strategy",
}

INDEX_ALIASES: Dict[str, str] = {
    "Nifty F&O": "NIFTY F&O",
    "NIFTY FNO": "NIFTY F&O",
    "F&O": "NIFTY F&O",
    "All NSE F&O": "NIFTY F&O",
    "Nifty 500": "NIFTY F&O",
    "NIFTY 500": "NIFTY F&O",
    "Momentum 50": "NIFTY500 MOMENTUM 50",
    "Nifty500 Momentum 50": "NIFTY500 MOMENTUM 50",
    "Nifty Midcap150 Momentum 50": "NIFTY500 MOMENTUM 50",
}

INDEX_ORDER: List[str] = list(INDEX_CONSTITUENTS.keys())
INDEX_META: List[Dict] = [
    {"name": name, "category": INDEX_CATEGORY.get(name, "Index"), "count": len(INDEX_CONSTITUENTS[name])}
    for name in INDEX_ORDER
]


def resolve_index_name(name: str) -> str:
    if name in INDEX_CONSTITUENTS:
        return name
    if name in INDEX_ALIASES:
        return INDEX_ALIASES[name]
    low = (name or "").strip().lower()
    for k in INDEX_ORDER:
        if k.lower() == low:
            return k
    for ak, av in INDEX_ALIASES.items():
        if ak.lower() == low:
            return av
    return "NIFTY F&O"


def get_settings() -> Dict[str, str]:
    """Read current settings from environment variables."""
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=True)
    return {
        "APP_MODE": os.getenv("APP_MODE", "auto"),
        "APP_HOST": os.getenv("APP_HOST", "127.0.0.1").strip(),
        "ANGEL_API_KEY": os.getenv("ANGEL_API_KEY", "").strip(),
        "ANGEL_CLIENT_CODE": os.getenv("ANGEL_CLIENT_CODE", "").strip(),
        "ANGEL_PIN": os.getenv("ANGEL_PIN", "").strip(),
        "ANGEL_TOTP_SECRET": os.getenv("ANGEL_TOTP_SECRET", "").strip(),
        "APP_AUTH_USER": os.getenv("APP_AUTH_USER", "").strip(),
        "APP_AUTH_PASS": os.getenv("APP_AUTH_PASS", "").strip(),
    }


def has_smartapi_credentials() -> bool:
    """Return True when all four Angel One SmartAPI credentials are populated."""
    cfg = get_settings()
    if cfg["APP_MODE"].lower() == "simulation":
        return False
    return all(
        bool(cfg[k])
        for k in ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_PIN", "ANGEL_TOTP_SECRET")
    )


def save_settings_to_env(updates: Dict[str, str]) -> Dict[str, str]:
    """Persist SmartAPI settings into .env file and reload environment."""
    if not ENV_PATH.exists():
        ENV_PATH.write_text("", encoding="utf-8")
    allowed = {
        "APP_MODE",
        "ANGEL_API_KEY",
        "ANGEL_CLIENT_CODE",
        "ANGEL_PIN",
        "ANGEL_TOTP_SECRET",
        "APP_AUTH_USER",
        "APP_AUTH_PASS",
    }
    for key, val in updates.items():
        if key in allowed:
            clean_val = str(val).strip()
            set_key(str(ENV_PATH), key, clean_val)
            os.environ[key] = clean_val
    return get_settings()


_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]", "testserver"})


def is_remote_or_proxied(headers, client_host: str = "") -> bool:
    """Detect reverse-proxy headers (e.g. Nginx on 127.0.0.1) or non-local Host headers."""
    if headers.get("x-forwarded-for") or headers.get("x-real-ip") or headers.get("forwarded"):
        return True
    host_hdr = (headers.get("host") or "").strip().lower()
    if host_hdr:
        if host_hdr.startswith("["):
            host_only = host_hdr.split("]", 1)[0] + "]"
        else:
            host_only = host_hdr.split(":", 1)[0]
        if host_only not in _LOCAL_HOSTS:
            return True
    if client_host and client_host.lower() not in _LOCAL_HOSTS:
        return True
    return False


def is_cross_site_mutation(method: str, path: str, headers) -> bool:
    """Block cross-site POST/PUT/DELETE/PATCH requests to /api/* (CSRF guard)."""
    if method.upper() not in ("POST", "PUT", "PATCH", "DELETE"):
        return False
    if not path.startswith("/api/"):
        return False
    sec_fetch = (headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch == "cross-site":
        return True
    origin = (headers.get("origin") or "").strip().lower()
    if origin:
        if origin == "null":
            return True
        try:
            from urllib.parse import urlparse
            orig_host = (urlparse(origin).netloc or "").strip().lower()
            req_host = (headers.get("host") or "").strip().lower()
            if orig_host and req_host and orig_host != req_host:
                return True
        except Exception:
            return True
    return False
