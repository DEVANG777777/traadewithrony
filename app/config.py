"""Application configuration, Angel One settings persistence, and full 41-Index NSE universe."""

from __future__ import annotations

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
    for idx, sym in enumerate(ALL_FNO_SYMBOLS)
}

# Comprehensive NSE / BSE Index Definitions (Broad Market, Sectoral, Thematic, Strategy)
INDEX_CONSTITUENTS: Dict[str, List[str]] = {
    "All NSE F&O": ALL_FNO_SYMBOLS,
    "Nifty 50": [
        "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "SBIN", "LT", "BHARTIARTL",
        "AXISBANK", "KOTAKBANK", "ITC", "SUNPHARMA", "BAJFINANCE", "BAJAJFINSV", "MARUTI",
        "M&M", "HCLTECH", "WIPRO", "NTPC", "POWERGRID", "TATASTEEL", "ADANIPORTS", "ADANIENT",
        "TITAN", "ULTRACEMCO", "HINDUNILVR", "ASIANPAINT", "NESTLEIND", "BAJAJ-AUTO",
        "EICHERMOT", "HEROMOTOCO", "DRREDDY", "CIPLA", "APOLLOHOSP", "JSWSTEEL", "HINDALCO",
        "GRASIM", "TECHM", "COALINDIA", "ONGC", "BPCL", "BRITANNIA", "TATACONSUM",
        "SBILIFE", "HDFCLIFE", "SHRIRAMFIN", "TRENT", "BEL", "INDUSINDBK", "JIOFIN",
    ],
    "Nifty Next 50": [
        "HAL", "ETERNAL", "INDIGO", "DLF", "PFC", "RECLTD", "CHOLAFIN", "SIEMENS",
        "GAIL", "PIDILITIND", "HAVELLS", "DIVISLAB", "PNB", "BANKBARODA", "CANBK",
        "VEDL", "HINDZINC", "IOC", "AMBUJACEM", "SHREECEM", "DMART", "TATAPOWER",
        "ADANIGREEN", "ADANIENSOL", "ADANIPOWER", "BOSCHLTD", "TVSMOTOR", "MOTHERSON",
        "TORNTPHARM", "ZYDUSLIFE", "VBL", "GODREJCP", "DABUR", "MARICO", "ICICIGI",
        "ICICILIFE", "LICI", "UNITDSPR", "NAUKRI", "LODHA", "IRFC", "CGPOWER", "ABB",
    ],
    "Nifty 100": [],  # Populated below as Nifty 50 + Next 50
    "Nifty 200": ALL_FNO_SYMBOLS[:170],
    "Nifty 500": ALL_FNO_SYMBOLS,
    "Nifty Midcap 50": [
        "ASHOKLEY", "ASTRAL", "AUBANK", "AUROPHARMA", "BHARATFORG", "BHEL", "COFORGE",
        "COLPAL", "CONCOR", "CUMMINSIND", "DIXON", "FEDERALBNK", "GODREJPROP", "HDFCAMC",
        "HINDPETRO", "IDFCFIRSTB", "INDHOTEL", "INDUSTOWER", "JINDALSTEL", "JUBLFOOD",
        "LUPIN", "MAXHEALTH", "MPHASIS", "MRF" if "MRF" in STOCK_CATALOG else "TIINDIA",
        "MUTHOOTFIN", "NAUKRI", "NMDC", "OBEROIRLTY", "OFSS", "PAGEIND", "PERSISTENT",
        "PETRONET", "PHOENIXLTD", "PIIND", "POLYCAB", "PRESTIGE", "SAIL", "SBICARD",
        "SRF", "SUPREMEIND", "SUZLON", "TATAELXSI", "UPL", "VOLTAS", "YESBANK",
    ],
    "Nifty Midcap 100": [
        "360ONE", "ABCAPITAL", "ALKEM", "ASHOKLEY", "ASTRAL", "AUBANK", "AUROPHARMA",
        "BANDHANBNK", "BANKINDIA", "BDL", "BHARATFORG", "BHEL", "BIOCON", "BLUESTARCO",
        "BSE", "CAMS", "CDSL", "COCHINSHIP", "COFORGE", "COLPAL", "CONCOR", "COROMANDEL",
        "CROMPTON", "CUMMINSIND", "DABUR", "DATAPATTNS", "DELHIVERY", "DIXON", "FEDERALBNK",
        "FORTIS", "GLENMARK", "GMRAIRPORT", "GODREJPROP", "HDFCAMC", "HINDPETRO", "HUDCO" if "HUDCO" in STOCK_CATALOG else "NBCC",
        "IDFCFIRSTB", "INDHOTEL", "INDIANB", "INDUSTOWER", "JINDALSTEL", "JUBLFOOD",
        "KALYANKJIL", "KEI", "KFINTECH", "KPITTECH", "LAURUSLABS", "LICHSGFIN", "LTF",
        "LUPIN", "MAHABANK", "MANKIND", "MAXHEALTH", "MAZDOCK", "MCX", "MFSL", "MOTILALOFS",
        "MPHASIS", "MUTHOOTFIN", "NAM-INDIA", "NATIONALUM", "NAVINFLUOR", "NHPC", "NMDC",
        "NYKAA", "OBEROIRLTY", "OFSS", "OIL", "PATANJALI", "PAYTM", "PERSISTENT", "PETRONET",
        "PHOENIXLTD", "PIIND", "POLICYBZR", "POLYCAB", "PRESTIGE", "RVNL", "SAIL", "SBICARD",
        "SOLARINDS", "SONACOMS", "SRF", "SUPREMEIND", "SUZLON", "SWIGGY", "TATAELXSI",
        "TIINDIA", "UNIONBANK", "UPL", "VOLTAS", "YESBANK",
    ],
    "Nifty Midcap 150": [],  # populated below
    "Nifty Midcap Select": [
        "ASHOKLEY", "ASTRAL", "AUBANK", "AUROPHARMA", "BHARATFORG", "BHEL", "COFORGE",
        "CONCOR", "CUMMINSIND", "DIXON", "FEDERALBNK", "GODREJPROP", "HDFCAMC",
        "HINDPETRO", "IDFCFIRSTB", "INDHOTEL", "INDUSTOWER", "JUBLFOOD", "LUPIN",
        "MAXHEALTH", "MPHASIS", "OBEROIRLTY", "OFSS", "PERSISTENT", "PIIND", "POLYCAB",
        "SRF", "SUPREMEIND", "TIINDIA", "UPL", "VOLTAS",
    ],
    "Nifty Smallcap 100": [
        "ACUTAAS", "AMBER", "ANANDRATHI", "ANGELONE", "APARINDS", "ATHERENERG", "BLUESTARCO",
        "CAMS", "CDSL", "COCHINSHIP", "CROMPTON", "CUB", "DATAPATTNS", "DELHIVERY",
        "FORCEMOT", "GODFRYPHLP", "GVT&D", "INOXWIND", "KARURVYSYA", "KAYNES", "KEI",
        "KFINTECH", "LAURUSLABS", "MANAPPURAM", "MCX", "NATIONALUM", "NBCC", "PGEL",
        "PNBHOUSING", "POWERINDIA", "PREMIERENE", "RADICO", "RBLBANK", "SAGILITY",
        "SYRMA", "UJJIVANSFB", "UNOMINDA", "VMM", "WAAREEENER",
    ],
    "Nifty Smallcap 250": [
        "ACUTAAS", "AMBER", "ANANDRATHI", "ANGELONE", "APARINDS", "ATHERENERG", "BANDHANBNK",
        "BLUESTARCO", "CAMS", "CDSL", "COCHINSHIP", "CROMPTON", "CUB", "DATAPATTNS",
        "DELHIVERY", "FORCEMOT", "GLENMARK", "GODFRYPHLP", "GVT&D", "IDEA", "INOXWIND",
        "KARURVYSYA", "KAYNES", "KEI", "KFINTECH", "LAURUSLABS", "MANAPPURAM", "MCX",
        "NATIONALUM", "NBCC", "PGEL", "PNBHOUSING", "POWERINDIA", "PREMIERENE", "RADICO",
        "RBLBANK", "SAGILITY", "SUZLON", "SYRMA", "UJJIVANSFB", "UNOMINDA", "VMM",
        "WAAREEENER",
    ],
    "Nifty LargeMidcap 250": ALL_FNO_SYMBOLS[:180],
    "Nifty Bank": [
        "HDFCBANK", "ICICIBANK", "SBIN", "KOTAKBANK", "AXISBANK", "INDUSINDBK",
        "BANKBARODA", "PNB", "FEDERALBNK", "AUBANK", "IDFCFIRSTB", "CANBK",
    ],
    "Nifty PSU Bank": [
        "SBIN", "BANKBARODA", "PNB", "CANBK", "BANKINDIA", "INDIANB",
        "MAHABANK", "UNIONBANK",
    ],
    "Nifty Private Bank": [
        "HDFCBANK", "ICICIBANK", "KOTAKBANK", "AXISBANK", "INDUSINDBK",
        "FEDERALBNK", "IDFCFIRSTB", "BANDHANBNK", "CUB", "KARURVYSYA", "RBLBANK", "YESBANK",
    ],
    "Nifty Financial Services": [
        "HDFCBANK", "ICICIBANK", "SBIN", "KOTAKBANK", "AXISBANK", "BAJFINANCE",
        "BAJAJFINSV", "SHRIRAMFIN", "SBILIFE", "HDFCLIFE", "ICICIGI", "ICICILIFE",
        "CHOLAFIN", "PFC", "RECLTD", "MUTHOOTFIN", "LICHSGFIN", "LICI", "SBICARD",
        "HDFCAMC", "JIOFIN", "ABCAPITAL", "360ONE", "ANGELONE", "BSE", "MCX", "CDSL", "KFINTECH",
    ],
    "Nifty IT": [
        "TCS", "INFY", "HCLTECH", "WIPRO", "TECHM", "LTM", "COFORGE",
        "PERSISTENT", "MPHASIS", "OFSS", "KPITTECH", "TATAELXSI", "NAUKRI",
    ],
    "Nifty Auto": [
        "M&M", "MARUTI", "BAJAJ-AUTO", "EICHERMOT", "HEROMOTOCO", "TVSMOTOR",
        "ASHOKLEY", "BHARATFORG", "MOTHERSON", "BOSCHLTD", "SONACOMS", "TIINDIA",
        "UNOMINDA", "FORCEMOT", "HYUNDAI", "ATHERENERG", "TMPV",
    ],
    "Nifty Pharma": [
        "SUNPHARMA", "CIPLA", "DRREDDY", "DIVISLAB", "LUPIN", "AUROPHARMA",
        "TORNTPHARM", "ALKEM", "BIOCON", "GLENMARK", "LAURUSLABS", "MANKIND", "ZYDUSLIFE",
    ],
    "Nifty Healthcare": [
        "SUNPHARMA", "CIPLA", "DRREDDY", "DIVISLAB", "APOLLOHOSP", "MAXHEALTH",
        "FORTIS", "LUPIN", "AUROPHARMA", "TORNTPHARM", "ALKEM", "BIOCON",
        "GLENMARK", "LAURUSLABS", "MANKIND", "ZYDUSLIFE", "ACUTAAS",
    ],
    "Nifty FMCG": [
        "ITC", "HINDUNILVR", "NESTLEIND", "BRITANNIA", "TATACONSUM", "VBL",
        "GODREJCP", "DABUR", "MARICO", "COLPAL", "PATANJALI", "UNITDSPR",
        "RADICO", "GODFRYPHLP",
    ],
    "Nifty Metal": [
        "TATASTEEL", "JSWSTEEL", "HINDALCO", "VEDL", "HINDZINC", "JINDALSTEL",
        "SAIL", "NMDC", "NATIONALUM", "APLAPOLLO", "ADANIENT",
    ],
    "Nifty Energy": [
        "RELIANCE", "NTPC", "POWERGRID", "ONGC", "BPCL", "IOC", "HINDPETRO",
        "GAIL", "OIL", "COALINDIA", "TATAPOWER", "ADANIGREEN", "ADANIENSOL",
        "ADANIPOWER", "JSWENERGY", "NHPC", "SUZLON", "INOXWIND", "WAAREEENER", "PREMIERENE",
    ],
    "Nifty Oil & Gas": [
        "RELIANCE", "ONGC", "BPCL", "IOC", "HINDPETRO", "GAIL", "OIL", "PETRONET",
        "ADANIENT", "IGL" if "IGL" in STOCK_CATALOG else "ATGL" if "ATGL" in STOCK_CATALOG else "RELIANCE",
    ],
    "Nifty Realty": [
        "DLF", "LODHA", "GODREJPROP", "OBEROIRLTY", "PRESTIGE", "PHOENIXLTD",
        "NBCC",
    ],
    "Nifty Defence": [
        "HAL", "BEL", "MAZDOCK", "COCHINSHIP", "BDL", "DATAPATTNS",
        "SOLARINDS", "BHARATFORG", "ASTRAL" if "ASTRAL" in STOCK_CATALOG else "BEL",
    ],
    "Nifty Infrastructure": [
        "LT", "RELIANCE", "BHARTIARTL", "NTPC", "POWERGRID", "ADANIPORTS",
        "ULTRACEMCO", "GRASIM", "SHREECEM", "AMBUJACEM", "SIEMENS", "ABB",
        "CGPOWER", "CUMMINSIND", "GMRAIRPORT", "INDIGO", "INDUSTOWER", "RVNL", "IRFC",
    ],
    "Nifty Commodities": [
        "RELIANCE", "TATASTEEL", "JSWSTEEL", "HINDALCO", "VEDL", "ULTRACEMCO",
        "GRASIM", "SHREECEM", "AMBUJACEM", "COALINDIA", "ONGC", "NTPC", "PIDILITIND",
        "SRF", "PIIND", "UPL", "COROMANDEL", "NAVINFLUOR",
    ],
    "Nifty Consumer Durables": [
        "TITAN", "DIXON", "HAVELLS", "VOLTAS", "BLUESTARCO", "CROMPTON",
        "AMBER", "PGEL", "KALYANKJIL", "WHIRLPOOL" if "WHIRLPOOL" in STOCK_CATALOG else "SYRMA",
    ],
    "Nifty Capital Markets": [
        "BSE", "MCX", "CDSL", "ANGELONE", "CAMS", "KFINTECH", "HDFCAMC",
        "NAM-INDIA", "MOTILALOFS", "ANANDRATHI", "360ONE",
    ],
    "Nifty PSE / CPSE": [
        "SBIN", "NTPC", "POWERGRID", "ONGC", "COALINDIA", "BPCL", "IOC",
        "HINDPETRO", "GAIL", "OIL", "HAL", "BEL", "BHEL", "PFC", "RECLTD",
        "NHPC", "NMDC", "NATIONALUM", "SAIL", "CONCOR", "RVNL", "IRFC",
        "NBCC", "MAZDOCK", "COCHINSHIP", "BDL",
    ],
    "Nifty India Digital": [
        "TCS", "INFY", "HCLTECH", "WIPRO", "TECHM", "BHARTIARTL", "ETERNAL",
        "SWIGGY", "PAYTM", "POLICYBZR", "NYKAA", "NAUKRI", "DELHIVERY",
        "PERSISTENT", "COFORGE", "KPITTECH", "OFSS", "TATAELXSI", "SAGILITY",
    ],
    "Nifty EV & New Age Auto": [
        "M&M", "MARUTI", "BAJAJ-AUTO", "TVSMOTOR", "EICHERMOT", "ATHERENERG",
        "HYUNDAI", "TMPV", "MOTHERSON", "SONACOMS", "BOSCHLTD", "KPITTECH",
        "TATAELXSI", "EXIDEIND" if "EXIDEIND" in STOCK_CATALOG else "UNOMINDA",
    ],
    "Nifty India Railways PSU": [
        "IRFC", "RVNL", "CONCOR", "BEL", "BHEL", "SIEMENS", "ABB", "CGPOWER", "TITAGARH" if "TITAGARH" in STOCK_CATALOG else "TIINDIA",
    ],
    "Nifty Midcap150 Momentum 50": [
        "TRENT", "HAL", "BEL", "DIXON", "MAZDOCK", "COCHINSHIP", "RVNL",
        "SUZLON", "KPITTECH", "OIL", "KALYANKJIL", "PRESTIGE", "OFSS",
        "CDSL", "MCX", "BSE", "PERSISTENT", "COFORGE", "CGPOWER", "POLYCAB",
        "CUMMINSIND", "SOLARINDS", "APARINDS", "KAYNES", "PGEL", "WAAREEENER",
        "PREMIERENE", "BDL", "DATAPATTNS", "GVT&D",
    ],
    "Nifty200 Momentum 30": [
        "TRENT", "BEL", "HAL", "M&M", "BHARTIARTL", "SUNPHARMA", "BAJAJ-AUTO",
        "ICICIBANK", "SBIN", "NTPC", "PFC", "RECLTD", "VEDL", "HINDZINC",
        "DIXON", "PERSISTENT", "COFORGE", "TVSMOTOR", "INDIGO", "CHOLAFIN",
        "CGPOWER", "SIEMENS", "ABB", "CUMMINSIND", "POLYCAB", "SOLARINDS",
    ],
    "Nifty200 Alpha 30": [
        "TRENT", "BEL", "HAL", "DIXON", "MAZDOCK", "COCHINSHIP", "BSE",
        "CDSL", "MCX", "KALYANKJIL", "KAYNES", "PERSISTENT", "COFORGE",
        "PRESTIGE", "OFSS", "SOLARINDS", "SUZLON", "POWERINDIA", "APARINDS",
        "CUMMINSIND", "M&M", "BAJAJ-AUTO", "TVSMOTOR", "JSWENERGY",
    ],
    "Nifty India Manufacturing": [
        "M&M", "MARUTI", "BAJAJ-AUTO", "LT", "SUNPHARMA", "TATASTEEL", "JSWSTEEL",
        "HINDALCO", "BEL", "HAL", "SIEMENS", "ABB", "CGPOWER", "CUMMINSIND",
        "DIXON", "POLYCAB", "BHARATFORG", "MOTHERSON", "ASHOKLEY", "SUPREMEIND",
        "ASTRAL", "SOLARINDS", "APARINDS", "KEI", "VOLTAS", "BLUESTARCO",
    ],
    "Nifty Services Sector": [
        "HDFCBANK", "ICICIBANK", "SBIN", "KOTAKBANK", "AXISBANK", "BAJFINANCE",
        "TCS", "INFY", "HCLTECH", "WIPRO", "BHARTIARTL", "INDIGO", "ETERNAL",
        "SWIGGY", "DMART", "INDHOTEL", "NAUKRI", "ADANIPORTS", "CONCOR", "MAXHEALTH",
    ],
    "BSE Sensex 30": [
        "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "SBIN", "LT",
        "BHARTIARTL", "AXISBANK", "KOTAKBANK", "ITC", "SUNPHARMA", "BAJFINANCE",
        "BAJAJFINSV", "MARUTI", "M&M", "HCLTECH", "NTPC", "POWERGRID", "TATASTEEL",
        "ADANIPORTS", "TITAN", "ULTRACEMCO", "HINDUNILVR", "ASIANPAINT", "NESTLEIND",
        "TECHM", "INDUSINDBK", "ETERNAL", "TRENT",
    ],
}

# Populate composite indices cleanly
INDEX_CONSTITUENTS["Nifty 100"] = list(dict.fromkeys(INDEX_CONSTITUENTS["Nifty 50"] + INDEX_CONSTITUENTS["Nifty Next 50"]))
INDEX_CONSTITUENTS["Nifty Midcap 150"] = list(dict.fromkeys(INDEX_CONSTITUENTS["Nifty Midcap 100"] + INDEX_CONSTITUENTS["Nifty Midcap 50"]))

# Keep every constituent valid in STOCK_CATALOG
for _idx_name, _syms in list(INDEX_CONSTITUENTS.items()):
    INDEX_CONSTITUENTS[_idx_name] = [s for s in dict.fromkeys(_syms) if s in STOCK_CATALOG]

INDEX_CATEGORY: Dict[str, str] = {
    "All NSE F&O": "All F&O",
    "Nifty 50": "Broad",
    "Nifty Next 50": "Broad",
    "Nifty 100": "Broad",
    "Nifty 200": "Broad",
    "Nifty 500": "Broad",
    "Nifty Midcap 50": "Midcap",
    "Nifty Midcap 100": "Midcap",
    "Nifty Midcap 150": "Midcap",
    "Nifty Midcap Select": "Midcap",
    "Nifty Smallcap 100": "Smallcap",
    "Nifty Smallcap 250": "Smallcap",
    "Nifty LargeMidcap 250": "Broad",
    "Nifty Bank": "Sectoral",
    "Nifty PSU Bank": "Sectoral",
    "Nifty Private Bank": "Sectoral",
    "Nifty Financial Services": "Sectoral",
    "Nifty IT": "Sectoral",
    "Nifty Auto": "Sectoral",
    "Nifty Pharma": "Sectoral",
    "Nifty Healthcare": "Sectoral",
    "Nifty FMCG": "Sectoral",
    "Nifty Metal": "Sectoral",
    "Nifty Energy": "Sectoral",
    "Nifty Oil & Gas": "Sectoral",
    "Nifty Realty": "Sectoral",
    "Nifty Defence": "Thematic",
    "Nifty Infrastructure": "Thematic",
    "Nifty Commodities": "Thematic",
    "Nifty Consumer Durables": "Sectoral",
    "Nifty Capital Markets": "Thematic",
    "Nifty PSE / CPSE": "Thematic",
    "Nifty India Digital": "Thematic",
    "Nifty EV & New Age Auto": "Thematic",
    "Nifty India Railways PSU": "Thematic",
    "Nifty Midcap150 Momentum 50": "Strategy",
    "Nifty200 Momentum 30": "Strategy",
    "Nifty200 Alpha 30": "Strategy",
    "Nifty India Manufacturing": "Thematic",
    "Nifty Services Sector": "Sectoral",
    "BSE Sensex 30": "Broad",
}

INDEX_ALIASES: Dict[str, str] = {
    "Nifty": "Nifty 50",
    "Next 50": "Nifty Next 50",
    "Bank Nifty": "Nifty Bank",
    "Nifty Midcap": "Nifty Midcap 150",
    "Momentum 50": "Nifty Midcap150 Momentum 50",
    "FINNIFTY": "Nifty Financial Services",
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
    return "Nifty 50"


def get_settings() -> Dict[str, str]:
    """Read current settings from environment variables."""
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=True)
    return {
        "APP_MODE": os.getenv("APP_MODE", "auto"),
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
