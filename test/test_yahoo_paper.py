"""Yahoo adapter contracts; no external requests or operator database writes."""

import socket
from datetime import datetime, timedelta
from unittest.mock import Mock

import httpx
import pytest

from broker.yahoo.api import data
from broker.yahoo.api.auth_api import authenticate_broker
from broker.yahoo.catalog import instruments, yahoo_symbol
from broker.yahoo.streaming.yahoo_adapter import YahooWebSocketAdapter
from utils import broker_keys
from websocket_proxy.base_adapter import BaseBrokerWebSocketAdapter


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv("PAPER_ONLY", "true")
    def blocked(*args, **kwargs):
        raise AssertionError("External network access is forbidden in Yahoo adapter tests")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    data._charts.clear()
    data._backoff.clear()


@pytest.fixture
def chart():
    now = datetime.now(data.IST).replace(hour=12, minute=0, second=0, microsecond=0)
    yesterday = now - timedelta(days=1)
    return {
        "meta": {
            "symbol": "RELIANCE.NS", "currency": "INR", "regularMarketPrice": 123.5,
            "regularMarketTime": int(now.timestamp()), "regularMarketDayHigh": 125,
            "regularMarketDayLow": 120, "regularMarketVolume": 1000,
            # This is the close before the entire range, NOT the previous session.
            "chartPreviousClose": 98,
        },
        "timestamp": [int(yesterday.timestamp()), int(now.timestamp())],
        "indicators": {"quote": [{
            "open": [100, 121], "high": [124, 125], "low": [99, 120],
            "close": [122, 123.5], "volume": [800, 1000],
        }]},
    }


def install_transport(monkeypatch, handler):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(data, "get_httpx_client", lambda: client)
    return client


def test_quote_uses_actual_session_open_and_previous_close_and_caches(monkeypatch, chart):
    requests = []
    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={"chart": {"result": [chart], "error": None}})
    with install_transport(monkeypatch, handle):
        broker = data.BrokerData("local-session")
        first = broker.get_quotes("RELIANCE", "NSE")
        first["ltp"] = 1  # A caller cannot poison the cached source response.
        quote = broker.get_quotes("RELIANCE", "NSE")
    assert quote["ltp"] == 123.5
    assert quote["open"] == 121
    assert quote["prev_close"] == 122
    assert quote["timestamp"] == chart["meta"]["regularMarketTime"]
    assert quote["source"].endswith("(indicative, paper only)")
    assert "bid" not in quote and "ask" not in quote
    assert len(requests) == 1
    assert requests[0].url.params["interval"] == "1d"


@pytest.mark.parametrize("damage", ["wrong_symbol", "missing_price", "nan_price", "missing_candle", "currency"])
def test_bad_quotes_fail_without_inventing_a_price(monkeypatch, chart, damage):
    if damage == "wrong_symbol":
        chart["meta"]["symbol"] = "INFY.NS"
    elif damage == "missing_price":
        chart["meta"].pop("regularMarketPrice")
    elif damage == "nan_price":
        chart["meta"]["regularMarketPrice"] = "NaN"
    elif damage == "missing_candle":
        chart["timestamp"] = []
    else:
        chart["meta"]["currency"] = "USD"
    with install_transport(monkeypatch, lambda request: httpx.Response(200, json={"chart": {"result": [chart]}})):
        with pytest.raises(data.YahooDataError):
            data.BrokerData(None).get_quotes("RELIANCE", "NSE")


def test_rate_limit_backs_off_instead_of_polling_or_returning_zero(monkeypatch):
    handler = Mock(return_value=httpx.Response(429))
    with install_transport(monkeypatch, handler):
        for _ in range(2):
            with pytest.raises(data.YahooDataError, match="five minutes"):
                data.BrokerData(None).get_quotes("RELIANCE", "NSE")
    assert handler.call_count == 1


def test_http_failure_is_explicit(monkeypatch):
    with install_transport(monkeypatch, lambda request: httpx.Response(503)):
        with pytest.raises(data.YahooDataError, match="request failed"):
            data.BrokerData(None).get_quotes("RELIANCE", "NSE")


def test_history_preserves_source_seconds_and_ohlc_and_omits_nulls(monkeypatch, chart):
    chart["indicators"]["quote"][0]["open"][0] = None
    requests = []
    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={"chart": {"result": [chart]}})
    with install_transport(monkeypatch, handle):
        df = data.BrokerData(None).get_history("RELIANCE", "NSE", "D", "2026-01-01", "2026-12-08")
    assert df.to_dict("records") == [{
        "timestamp": chart["timestamp"][1], "open": 121.0, "high": 125.0, "low": 120.0,
        "close": 123.5, "volume": 1000.0, "oi": 0,
    }]
    assert requests[0].url.params["interval"] == "1d"
    assert int(requests[0].url.params["period2"]) == int(datetime(2026, 12, 9, tzinfo=data.IST).timestamp())


def test_unavailable_intraday_window_is_refused_before_network():
    with pytest.raises(ValueError, match="last 7 days"):
        data.BrokerData(None).get_history("RELIANCE", "NSE", "1m", "2000-01-01", "2000-01-02")
    with pytest.raises(ValueError, match="does not support interval"):
        data.BrokerData(None).get_history("RELIANCE", "NSE", "1s", "2026-12-01", "2026-12-02")


def test_no_credentials_or_live_execution_when_lock_is_off(monkeypatch):
    assert broker_keys.resolve("yahoo").api_key == ""
    token, error = authenticate_broker()
    assert token and error is None
    monkeypatch.setenv("PAPER_ONLY", "false")
    with pytest.raises(broker_keys.BrokerKeysRefused, match="PAPER_ONLY"):
        broker_keys.resolve("yahoo")
    with pytest.raises(PermissionError, match="PAPER_ONLY"):
        authenticate_broker()
    with pytest.raises(PermissionError):
        data.BrokerData(None)


def test_catalog_maps_indices_and_punctuation_and_rejects_derivatives():
    assert yahoo_symbol("BANKNIFTY", "NSE_INDEX") == "^NSEBANK"
    assert yahoo_symbol("M&M", "NSE") == "M&M.NS"
    assert yahoo_symbol("ADVENTHTL", "NSE") == "ADVENTHTL.NS"
    with pytest.raises(ValueError, match="F&O is unavailable"):
        yahoo_symbol("NIFTY26DEC26000CE", "NFO")
    with pytest.raises(data.YahooDataError, match="no market depth"):
        data.BrokerData(None).get_depth("RELIANCE", "NSE")


def test_catalog_loads_new_nse_listings_and_preserves_index_benchmarks():
    rows = list(instruments(
        "SYMBOL,NAME OF COMPANY, SERIES\n"
        "ADVENTHTL,Advent Hotels International Limited,EQ\n"
        "M&M,Mahindra and Mahindra,EQ\n"
    ))
    assert rows[0]["symbol"] == "ADVENTHTL"
    assert rows[0]["brsymbol"] == "ADVENTHTL.NS"
    assert rows[0]["exchange"] == "NSE"
    assert any(row["symbol"] == "BANKNIFTY" and row["exchange"] == "NSE_INDEX" for row in rows)
    with pytest.raises(ValueError, match="valid equity listing"):
        list(instruments("<html>Blocked</html>"))
    with pytest.raises(ValueError, match="empty equity listing"):
        list(instruments("SYMBOL,NAME OF COMPANY\n"))


def test_invalid_listing_does_not_clear_the_existing_catalog(monkeypatch):
    from broker.yahoo.database import master_contract_db as master

    session = Mock()
    table = Mock()
    monkeypatch.setattr(master, "db_session", session)
    monkeypatch.setattr(master, "SymToken", table)
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
        200, text="SYMBOL,NAME OF COMPANY\nRELIANCE,Reliance Industries\nBHEL,\n",
    ))) as client:
        monkeypatch.setattr(master, "get_httpx_client", lambda: client)
        with pytest.raises(ValueError, match="invalid equity listing row"):
            master.master_contract_download()
    table.query.delete.assert_not_called()
    session.bulk_insert_mappings.assert_not_called()
    session.commit.assert_not_called()


def test_polling_preserves_timestamp_and_does_not_publish_on_failure(monkeypatch, chart):
    def base_init(self):
        self.subscriptions = {}
        self.logger = Mock()
    monkeypatch.setattr(BaseBrokerWebSocketAdapter, "__init__", base_init)
    monkeypatch.setattr(BaseBrokerWebSocketAdapter, "cleanup_zmq", lambda self: None)
    adapter = YahooWebSocketAdapter()
    adapter.initialize("yahoo", "test-user")
    adapter.publish_market_data = Mock()
    assert adapter.subscribe("RELIANCE", "NSE", 3)["status"] == "error"
    assert adapter.subscribe("RELIANCE", "NSE", 1)["status"] == "success"
    with install_transport(monkeypatch, lambda request: httpx.Response(200, json={"chart": {"result": [chart]}})):
        adapter._poll()
    topic, message = adapter.publish_market_data.call_args.args
    assert topic == "NSE_RELIANCE_LTP"
    assert message["timestamp"] == chart["meta"]["regularMarketTime"] * 1000
    adapter.publish_market_data.reset_mock()
    monkeypatch.setattr(adapter.data, "get_quotes", Mock(side_effect=data.YahooDataError("unavailable")))
    adapter._poll()
    adapter.publish_market_data.assert_not_called()
    adapter.logger.exception.assert_called_once()
    adapter.unsubscribe("RELIANCE", "NSE", 1)
    assert not adapter.subscriptions


def test_yahoo_quotes_drive_a_paper_round_trip_and_fee_ledger(monkeypatch, chart):
    from decimal import Decimal

    from test_gthread_sandbox_support import (
        configs_restored, funds_of, prepare_databases, release_sessions, reset_user, run_in_thread,
    )
    from database.sandbox_db import SandboxOrders, SandboxTrades
    from sandbox.charges import config_keys, default_config_values
    from database.sandbox_db import set_configs
    import restx_api  # noqa: F401
    from services import place_order_service, sandbox_service

    user = "yahoo_paper_roundtrip_test"
    prepare_databases()
    reset_user(user)
    monkeypatch.setattr(sandbox_service, "get_user_id_from_apikey", lambda key: user)
    live_import = Mock(side_effect=AssertionError("Paper order must not load a live order module"))
    monkeypatch.setattr(place_order_service, "import_broker_module", live_import)
    initial = funds_of(user)["available"]
    try:
        with configs_restored(list(config_keys())):
            assert set_configs(default_config_values())
            for action, price in (("BUY", 123.5), ("SELL", 124.5)):
                chart["meta"]["regularMarketPrice"] = price
                data._charts.clear()
                with install_transport(monkeypatch, lambda request: httpx.Response(200, json={"chart": {"result": [chart]}})):
                    quote = data.BrokerData(None).get_quotes("RELIANCE", "NSE")
                order = {
                    "symbol": "RELIANCE", "exchange": "NSE", "action": action,
                    "quantity": 2, "pricetype": "MARKET", "product": "CNC",
                    "strategy": "yahoo-adapter-test",
                }
                ok, response, status = run_in_thread(lambda: place_order_service.place_order_with_auth(
                    order, "local-session", "yahoo", {"apikey": "test-key"}, emit_event=False,
                    prefetched_quote=quote,
                ))
                assert ok and status == 200 and response["mode"] == "analyze", response
            release_sessions()
            assert all(row.order_status == "complete" for row in SandboxOrders.query.filter_by(user_id=user))
            trades = SandboxTrades.query.filter_by(user_id=user).all()
            assert len(trades) == 2
            assert {row.price for row in trades} == {Decimal("123.50"), Decimal("124.50")}
            funds = funds_of(user)
            assert funds["realized"] == Decimal("2.00")
            assert funds["used"] == 0
            assert funds["charges"] > 0
            assert funds["available"] == initial + Decimal("2.00") - funds["charges"]
            live_import.assert_not_called()
    finally:
        release_sessions()
        reset_user(user)
