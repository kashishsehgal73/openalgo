from broker.yahoo.api.auth_api import require_paper_only
from broker.yahoo.catalog import NSE_LIST_URL, instruments
from database.symbol import SymToken, db_session
from utils.httpx_client import get_httpx_client
from utils.logging import get_logger

logger = get_logger(__name__)


def master_contract_download():
    """Fetch and validate the listing before atomically replacing the symbol master."""
    require_paper_only()
    response = get_httpx_client().get(
        NSE_LIST_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=20,
    )
    response.raise_for_status()
    rows = list(instruments(response.text))
    try:
        SymToken.query.delete()
        db_session.bulk_insert_mappings(SymToken, rows)
        db_session.commit()
    except Exception:
        db_session.rollback()
        logger.exception("Could not load the Yahoo paper symbol catalog")
        raise
    finally:
        db_session.remove()
    return {"status": "success", "message": f"Yahoo paper catalog loaded: {len(rows)} NSE shares and indices."}
