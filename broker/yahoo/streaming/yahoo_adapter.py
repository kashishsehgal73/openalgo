"""Bridge indicative HTTP snapshots onto OpenAlgo's local streaming bus."""

from broker.yahoo.api.auth_api import require_paper_only
from broker.yahoo.api.data import POLL_SECONDS, BrokerData, YahooDataError
from broker.yahoo.catalog import yahoo_symbol
from utils import real_threading
from websocket_proxy.base_adapter import BaseBrokerWebSocketAdapter


class YahooWebSocketAdapter(BaseBrokerWebSocketAdapter):
    def __init__(self):
        super().__init__()
        self._lock = real_threading.Lock()
        self._stop = real_threading.Event()
        self._wake = real_threading.Event()
        self._thread = None

    def initialize(self, broker_name, user_id, auth_data=None):
        require_paper_only()
        self.data = BrokerData(None)

    def connect(self):
        require_paper_only()
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self.connected = True
        self._thread = real_threading.Thread(target=self._run, daemon=True, name="yahoo-paper-data")
        self._thread.start()

    def subscribe(self, symbol, exchange, mode=2, depth_level=5):
        try:
            require_paper_only()
            yahoo_symbol(symbol, exchange)
        except (ValueError, PermissionError) as exc:
            return self._create_error_response("UNSUPPORTED", str(exc))
        if mode not in (1, 2):
            return self._create_error_response("UNSUPPORTED", "Yahoo provides indicative LTP/quotes only, not market depth.")
        with self._lock:
            key = (symbol, exchange, mode)
            if key not in self.subscriptions and len(self.subscriptions) >= 20:
                return self._create_error_response("LIMIT", "Yahoo paper polling supports 20 subscriptions at a time.")
            self.subscriptions[key] = (symbol, exchange, mode)
        self._wake.set()
        return self._create_success_response("Indicative Yahoo snapshots (60-second polling).")

    def unsubscribe(self, symbol, exchange, mode=2):
        with self._lock:
            self.subscriptions.pop((symbol, exchange, mode), None)
        return self._create_success_response("Unsubscribed.")

    def _poll(self):
        with self._lock:
            subscriptions = list(self.subscriptions.values())
        for symbol, exchange, mode in subscriptions:
            if self._stop.is_set():
                break
            try:
                quote = self.data.get_quotes(symbol, exchange)
                self.publish_market_data(
                    f"{exchange}_{symbol}_{'LTP' if mode == 1 else 'QUOTE'}",
                    {**quote, "symbol": symbol, "exchange": exchange, "mode": mode,
                     "timestamp": quote["timestamp"] * 1000},
                )
            except (YahooDataError, PermissionError, ValueError):
                self.logger.exception("Yahoo paper quote unavailable for %s:%s; no price published", exchange, symbol)

    def _run(self):
        while not self._stop.is_set():
            self._wake.clear()
            self._poll()
            self._wake.wait(POLL_SECONDS)

    def disconnect(self):
        self.connected = False
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=20)
            if self._thread.is_alive():
                raise RuntimeError("Yahoo polling did not stop; its publisher was not closed.")
            self._thread = None
        self.cleanup_zmq()
