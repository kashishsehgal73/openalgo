"""Unofficial, read-only Yahoo chart data. No synthetic prices or depth."""

import math
import time
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
import pandas as pd

from broker.yahoo.api.auth_api import require_paper_only
from broker.yahoo.catalog import yahoo_symbol
from utils.httpx_client import get_httpx_client
from utils.thread_safe_cache import LockedTTLCache

IST = ZoneInfo("Asia/Kolkata")
POLL_SECONDS = 60
_charts = LockedTTLCache(maxsize=256, ttl=POLL_SECONDS)
_backoff = LockedTTLCache(maxsize=1, ttl=300)


class YahooDataError(RuntimeError):
    pass


def _chart(ticker: str, params: dict) -> dict:
    require_paper_only()
    key = (ticker, tuple(sorted(params.items())))
    cached = _charts.get(key)
    if cached is not None:
        return cached
    if _backoff.get("rate_limited"):
        raise YahooDataError("Yahoo Finance is rate limiting requests. Retry in five minutes.")
    try:
        response = get_httpx_client().get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(ticker, safe='')}",
            params=params, headers={"User-Agent": "Mozilla/5.0"}, timeout=15,
        )
        if response.status_code == 429:
            _backoff["rate_limited"] = True
            raise YahooDataError("Yahoo Finance is rate limiting requests. Retry in five minutes.")
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise YahooDataError(f"Yahoo Finance data request failed: {exc}") from exc
    try:
        chart = response.json()["chart"]
        if chart.get("error"):
            raise YahooDataError(f"Yahoo Finance: {chart['error'].get('description', chart['error'])}")
        result = chart["result"][0]
        if result["meta"]["symbol"].upper() != ticker.upper():
            raise YahooDataError("Yahoo Finance returned a different instrument; data was refused.")
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise YahooDataError("Yahoo Finance returned an invalid or empty chart response.") from exc
    _charts[key] = result
    return result


def _number(value, label: str, *, positive=False) -> float:
    if isinstance(value, bool):
        raise YahooDataError(f"Yahoo Finance returned an invalid {label}.")
    try:
        number = float(value)
    except (ValueError, TypeError) as exc:
        raise YahooDataError(f"Yahoo Finance returned no valid {label}.") from exc
    if not math.isfinite(number) or (positive and number <= 0):
        raise YahooDataError(f"Yahoo Finance returned an invalid {label}.")
    return number


class BrokerData:
    timeframe_map = {
        "1m": "1m", "2m": "2m", "5m": "5m", "15m": "15m", "30m": "30m",
        "1h": "60m", "D": "1d", "W": "1wk", "M": "1mo",
    }

    def __init__(self, auth_token):
        require_paper_only()

    def get_quotes(self, symbol: str, exchange: str) -> dict:
        ticker = yahoo_symbol(symbol, exchange)
        result = _chart(ticker, {"range": "5d", "interval": "1d"})
        meta = result["meta"]
        if meta.get("currency") != "INR":
            raise YahooDataError("Yahoo Finance did not report an INR quote.")
        price = _number(meta.get("regularMarketPrice"), "last price", positive=True)
        timestamp = int(_number(meta.get("regularMarketTime"), "quote timestamp", positive=True))
        quote_day = datetime.fromtimestamp(timestamp, IST).date()
        try:
            dates = [datetime.fromtimestamp(t, IST).date() for t in result["timestamp"]]
            i = dates.index(quote_day)
            candles = result["indicators"]["quote"][0]
            opening = _number(candles["open"][i], "session open", positive=True)
            previous = next(
                (candles["close"][j] for j in range(i - 1, -1, -1) if candles["close"][j] is not None),
                None,
            )
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise YahooDataError("Yahoo Finance has no daily candle matching its quote session.") from exc
        return {
            "ltp": price,
            "open": opening,
            "high": _number(meta.get("regularMarketDayHigh"), "high", positive=True),
            "low": _number(meta.get("regularMarketDayLow"), "low", positive=True),
            "prev_close": _number(previous, "previous close", positive=True) if previous is not None else 0,
            "volume": _number(meta.get("regularMarketVolume"), "volume"),
            "timestamp": timestamp,
            "source": "Yahoo Finance (indicative, paper only)",
            "quote_age_seconds": max(0, int(time.time()) - timestamp),
        }

    def get_depth(self, symbol, exchange):
        raise YahooDataError("Yahoo Finance paper data has no market depth or bid/ask feed.")

    def get_history(self, symbol, exchange, interval, start_date, end_date):
        ticker = yahoo_symbol(symbol, exchange)
        if interval not in self.timeframe_map:
            raise ValueError(f"Yahoo Finance does not support interval {interval}.")
        start = datetime.strptime(str(start_date), "%Y-%m-%d").replace(tzinfo=IST)
        end = datetime.strptime(str(end_date), "%Y-%m-%d").replace(tzinfo=IST) + timedelta(days=1)
        if end <= start:
            raise ValueError("The history end date must not precede the start date.")
        # Refuse unavailable windows instead of silently truncating the request.
        days = 7 if interval == "1m" else 60 if interval.endswith("m") else 730 if interval == "1h" else None
        if days is not None and start < datetime.now(IST) - timedelta(days=days):
            raise ValueError(f"Yahoo {interval} history is limited to the last {days} days. Use daily candles for longer ranges.")
        result = _chart(ticker, {
            "period1": int(start.timestamp()), "period2": int(end.timestamp()),
            "interval": self.timeframe_map[interval],
        })
        try:
            timestamps = result.get("timestamp") or []
            values = result["indicators"]["quote"][0]
            rows = []
            for i, timestamp in enumerate(timestamps):
                prices = [values[column][i] for column in ("open", "high", "low", "close")]
                if any(value is None for value in prices):
                    continue
                prices = [_number(value, "candle price", positive=True) for value in prices]
                volume = values["volume"][i]
                rows.append({
                    "timestamp": int(timestamp), "open": prices[0], "high": prices[1],
                    "low": prices[2], "close": prices[3],
                    "volume": _number(volume, "volume") if volume is not None else 0,
                    "oi": 0,
                })
        except (KeyError, TypeError, IndexError) as exc:
            raise YahooDataError("Yahoo Finance returned malformed candles.") from exc
        return pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])
