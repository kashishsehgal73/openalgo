"""Paper-only safeguards for this local OpenAlgo installation."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from flask import Flask, session

import restx_api  # noqa: F401
from blueprints import auth, settings
from database import settings_db
from services import (
    analyzer_service,
    basket_order_service,
    place_order_service,
    sandbox_service,
    split_order_service,
)
from services.strategy_module import engine, order_dispatch, signals


@pytest.fixture(autouse=True)
def paper_only(monkeypatch):
    monkeypatch.setenv("PAPER_ONLY", "true")


def test_paper_only_overrides_a_stored_live_mode_and_refuses_a_live_switch(monkeypatch):
    monkeypatch.setenv("PAPER_ONLY", "false")
    settings_db.init_db()
    settings_db.set_analyze_mode(False)
    monkeypatch.setenv("PAPER_ONLY", "true")

    assert settings_db.get_analyze_mode() is True
    settings_db.init_db()
    assert settings_db.Settings.query.first().analyze_mode is True
    with pytest.raises(PermissionError, match="Live trading is disabled"):
        settings_db.set_analyze_mode(False)
    assert settings_db.get_analyze_mode() is True


def test_paper_only_is_the_safe_default(monkeypatch):
    monkeypatch.delenv("PAPER_ONLY")
    assert settings_db.get_analyze_mode() is True


@pytest.mark.parametrize("value", ["", "0", "invalid"])
def test_invalid_lock_values_fail_closed(monkeypatch, value):
    monkeypatch.setenv("PAPER_ONLY", value)
    assert settings_db.get_analyze_mode() is True


def test_mode_switch_api_reports_a_refusal_without_reconciling():
    with (
        patch.object(analyzer_service, "_reconcile_sandbox") as reconcile,
        patch.object(analyzer_service.log_executor, "submit"),
    ):
        success, response, status = analyzer_service.toggle_analyzer_mode_with_auth(
            {"mode": False}, "token", "broker", {"apikey": "test-key"}
        )
    assert not success
    assert status == 403
    assert "Live trading is disabled" in response["message"]
    reconcile.assert_not_called()


def test_mode_switch_ui_routes_report_a_refusal():
    app = Flask(__name__)
    app.secret_key = "test-only"
    with app.test_request_context():
        session["user"] = "test-user"
        session["logged_in"] = True
        response, status = auth.toggle_analyzer_mode_session.__wrapped__()
        assert status == 403
        assert "Live trading is disabled" in response.get_json()["message"]

        response, status = settings.set_mode.__wrapped__(0)
        assert status == 403
        assert "Live trading is disabled" in response.get_json()["error"]


def test_normal_order_uses_sandbox_without_calling_the_broker():
    with (
        patch.object(
            sandbox_service,
            "sandbox_place_order",
            return_value=(True, {"orderid": "SB-1"}, 200),
        ) as sandbox,
        patch.object(place_order_service, "import_broker_module") as import_broker,
    ):
        success, response, status = place_order_service.place_order_with_auth(
            {}, "token", "broker", {"apikey": "test-key"}, emit_event=False
        )
    assert success and status == 200 and response["orderid"] == "SB-1"
    sandbox.assert_called_once()
    import_broker.assert_not_called()


def test_force_live_order_is_refused_without_calling_the_broker():
    broker = Mock()
    broker.place_order_api.return_value = (SimpleNamespace(status=200), {}, "LIVE-1")

    with (
        patch.object(place_order_service, "get_analyze_mode", return_value=True),
        patch.object(place_order_service, "import_broker_module", return_value=broker),
    ):
        success, response, status = place_order_service.place_order_with_auth(
            {}, "token", "broker", {"apikey": "test-key"}, force_live=True
        )

    assert not success
    assert status == 403
    assert "Live trading is disabled" in response["message"]
    broker.place_order_api.assert_not_called()


def test_live_strategy_placement_and_cancellation_are_refused():
    binding = order_dispatch.BrokerBinding(broker="broker")
    with (
        patch.object(order_dispatch, "resolve_bound_auth", return_value=("token", "broker", None)),
        patch.object(
            place_order_service,
            "place_order_with_auth",
            return_value=(True, {"orderid": "LIVE-1"}, 200),
        ) as place,
        patch("services.cancel_order_service.import_broker_module") as import_broker,
    ):
        import_broker.return_value.cancel_order.return_value = ({"status": "success"}, 200)
        result = order_dispatch.dispatch_order(
            mode="live", api_key="test-key", order={}, binding=binding
        )
        cancel = order_dispatch.cancel_order(
            mode="live", api_key="test-key", broker_order_id="LIVE-1", binding=binding
        )

    assert not result.ok
    assert "Live trading is disabled" in result.error
    assert not cancel.ok
    assert "Live trading is disabled" in cancel.error
    place.assert_not_called()
    import_broker.assert_not_called()


def test_live_batch_and_signal_runs_are_refused_before_claiming():
    strategy = SimpleNamespace(
        id=1, user_id="test-user", strategy_kind="batch", current_run_id=None, live_enabled=True
    )
    with (
        patch.object(engine.store, "get_strategy", return_value=strategy),
        patch.object(engine, "_api_key_for") as api_key,
        patch.object(signals.store, "claim_strategy_for_run") as claim,
    ):
        result = engine.start_run(1, "test-user", "live")
        run_id, error = signals._day_run_locked(strategy)

    assert not result.ok and "Live trading is disabled" in result.error
    assert run_id is None and "Live trading is disabled" in error
    api_key.assert_not_called()
    claim.assert_not_called()


@pytest.mark.parametrize("service", [basket_order_service, split_order_service])
def test_basket_and_split_live_helpers_refuse_broker_calls(service):
    broker = Mock()
    broker.place_order_api.return_value = (SimpleNamespace(status=200), {}, "LIVE-1")
    result = service.place_single_order(
        {"symbol": "TEST", "quantity": "1"}, broker, "token", 1, 1
    )

    assert result["status"] == "error"
    assert "Live trading is disabled" in result["message"]
    broker.place_order_api.assert_not_called()
