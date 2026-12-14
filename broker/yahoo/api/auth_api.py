"""A local paper session, not a Yahoo account or broker authorization."""

import secrets

from utils.paper_only import PaperOnlyError, paper_only_enabled


def require_paper_only():
    if not paper_only_enabled():
        raise PaperOnlyError("Yahoo Finance requires the PAPER_ONLY safety lock to be enabled.")


def authenticate_broker(code=None):
    require_paper_only()
    return secrets.token_urlsafe(32), None
