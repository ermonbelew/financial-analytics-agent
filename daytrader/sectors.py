"""
Sector mapping + correlation grouping for the sector cap.

Groups tickers into correlated buckets so the agent can't pile into one theme
(e.g. five semiconductors) where a single sector move would hit everything at
once. Broad index ETFs and unmapped names are left uncapped.
"""

from __future__ import annotations

SECTOR_MAP = {
    # Semiconductors (incl. the SMH ETF)
    "NVDA": "Semiconductors", "AMD": "Semiconductors", "AVGO": "Semiconductors",
    "MU": "Semiconductors", "MRVL": "Semiconductors", "TSM": "Semiconductors",
    "SMCI": "Semiconductors", "SMH": "Semiconductors", "QCOM": "Semiconductors",
    "INTC": "Semiconductors", "TXN": "Semiconductors", "AMAT": "Semiconductors",
    "LRCX": "Semiconductors", "KLAC": "Semiconductors", "ON": "Semiconductors",
    "ADI": "Semiconductors", "NXPI": "Semiconductors", "MCHP": "Semiconductors",
    # Big tech / internet
    "AAPL": "Big Tech", "MSFT": "Big Tech", "GOOGL": "Big Tech", "GOOG": "Big Tech",
    "AMZN": "Big Tech", "META": "Big Tech", "NFLX": "Big Tech",
    # Software
    "PLTR": "Software", "CRM": "Software", "ORCL": "Software", "ADBE": "Software",
    "NOW": "Software", "SNOW": "Software", "PANW": "Software", "CRWD": "Software",
    "DDOG": "Software", "WDAY": "Software", "TEAM": "Software",
    # Data-center power / energy infrastructure
    "VRT": "Power/Infra", "GEV": "Power/Infra", "CEG": "Power/Infra",
    "VST": "Power/Infra", "ETN": "Power/Infra", "NEE": "Power/Infra",
    "PWR": "Power/Infra", "NRG": "Power/Infra",
    # Auto / EV
    "TSLA": "Auto/EV", "GM": "Auto/EV", "F": "Auto/EV", "RIVN": "Auto/EV",
    # Broad index ETFs (left uncapped)
    "SPY": "Index", "QQQ": "Index", "IWM": "Index", "DIA": "Index",
}

# Sectors that are NOT subject to the cap (broad/diversified or unknown).
UNCAPPED = {"Index", "Other"}


def underlying(symbol: str) -> str:
    """Leading letters of a symbol — maps an OCC option symbol to its underlying."""
    lead = ""
    for ch in symbol or "":
        if ch.isalpha():
            lead += ch
        else:
            break
    return lead or symbol


def sector_of(ticker: str) -> str:
    return SECTOR_MAP.get((ticker or "").upper(), "Other")
