"""Local safeguard for OpenAlgo's built-in broker order paths."""

import os

LIVE_TRADING_DISABLED_MESSAGE = "Live trading is disabled by the paper-only safety lock."


class PaperOnlyError(PermissionError):
    """A request attempted to disable the local paper-only safeguard."""


def paper_only_enabled() -> bool:
    """Default to paper-only unless an operator explicitly opts out."""
    return os.getenv("PAPER_ONLY", "true").strip().lower() != "false"
