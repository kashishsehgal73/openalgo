"""NSE's equity listing supplies search; Yahoo supplies the prices."""

import csv
import io
import re

NSE_LIST_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&.-]{0,39}")

INDICES = {
    "NIFTY": ("^NSEI", "NIFTY 50"),
    "BANKNIFTY": ("^NSEBANK", "NIFTY Bank"),
    "INDIAVIX": ("^INDIAVIX", "India VIX"),
}


def yahoo_symbol(symbol: str, exchange: str) -> str:
    if exchange == "NSE" and _SYMBOL.fullmatch(symbol):
        return f"{symbol}.NS"
    if exchange == "NSE_INDEX" and symbol in INDICES:
        return INDICES[symbol][0]
    raise ValueError(
        f"Yahoo paper data does not support {exchange}:{symbol}. "
        "Use an NSE share or an NSE_INDEX benchmark; F&O is unavailable."
    )


def instruments(csv_text: str):
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    if not reader.fieldnames or not {"SYMBOL", "NAME OF COMPANY"}.issubset(
        name.strip() for name in reader.fieldnames
    ):
        raise ValueError("NSE returned no valid equity listing. The existing symbol catalog was kept.")
    seen = set()
    for raw in reader:
        row = {key.strip(): (value or "").strip() for key, value in raw.items() if key}
        symbol = row["SYMBOL"]
        if not _SYMBOL.fullmatch(symbol) or not row["NAME OF COMPANY"]:
            raise ValueError("NSE returned an invalid equity listing row; the catalog was not replaced.")
        if symbol not in seen:
            seen.add(symbol)
            yield _instrument(symbol, "NSE", f"{symbol}.NS", row["NAME OF COMPANY"], "EQ", 0.05)
    if not seen:
        raise ValueError("NSE returned an empty equity listing. The existing symbol catalog was kept.")
    for symbol, (ticker, name) in INDICES.items():
        yield _instrument(symbol, "NSE_INDEX", ticker, name, "INDEX", 0.01)


def _instrument(symbol, exchange, ticker, name, kind, tick_size):
    return {
        "symbol": symbol, "exchange": exchange, "brsymbol": ticker,
        "brexchange": exchange, "token": ticker, "name": name,
        "lotsize": 1, "instrumenttype": kind, "tick_size": tick_size,
        "expiry": "", "strike": 0.0, "contract_value": 1.0,
    }
