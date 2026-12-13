"""Query API endpoint for frontend apps.

Provides CORS-protected access to Metabase and Matomo queries
for static HTML/JS apps served from /interactive.
"""

import asyncio
import logging
import re
from urllib.parse import urlparse

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response

from lib import attio, brevo
from lib.query import CallerType, execute_query
from web.can import can
from web.config import CORS_ALLOWED_ORIGINS

router = APIRouter(prefix="/api")
logger = logging.getLogger(__name__)


# FIXME(vperron): seems that there SHOULD be an already existing library for CORS handling.
def cors_headers(origin: str | None) -> dict:
    headers = {}
    if origin in CORS_ALLOWED_ORIGINS:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        headers["Access-Control-Allow-Headers"] = "Content-Type"
        headers["Access-Control-Allow-Credentials"] = "true"
    return headers


def validate_query_request(data: dict) -> str | None:
    if not data.get("source"):
        return "source is required"
    if data["source"] == "brevo" and not (data.get("instance") and data.get("method")):
        return f"instance and method are required for brevo: {', '.join(brevo.METHODS)}"
    if data["source"] == "attio" and not data.get("method"):
        return f"method is required for attio: {', '.join(attio.METHODS)}"
    if data["source"] in ("metabase", "matomo") and not data.get("instance"):
        return "instance is required for metabase and matomo sources"
    if data["source"] in (
        "data_inclusion",
        "autometa_tables_db",
        "dashboard_storage",
        "matometa_db",
        "appli_monrecap",
    ) and not data.get("sql"):
        return "sql is required for this source"
    return None


def dashboard_slug(referer: str | None) -> str | None:
    """Slug du TDB appelant, déduit de l'URL de la page qui fait l'appel."""
    match = re.search(r"/(?:interactive|dashboards)/([\w-]+)/", urlparse(referer or "").path)
    return match and match.group(1)


def coerce_timeout(value) -> int:
    # Why: client-supplied; bound it so it can't inject libpq options or set an unbounded statement_timeout.
    try:
        return max(1, min(int(value), 600))
    except TypeError, ValueError:
        return 60


# FIXME(vperron): many code smells here.
# - the variable bodies but a dingle API entry seems like a bad practice,
#   we should probably have a metabase query and a matomo query endpoints.
# - we should check that caller & tiemout are actually used.
# - manual handling of every possible exception : we should RAISE.
# In general the function makes me nervous.
@router.options("/query", dependencies=[can("preflight", "query")])
def preflight(request: Request):
    """Why: le navigateur envoie le contrôle préalable CORS sans cookie ; exiger une session le ferait toujours échouer."""
    return Response(status_code=204, headers=cors_headers(request.headers.get("Origin")))


@router.post("/query", dependencies=[can("run", "query")])
async def query(request: Request):
    """
    Execute a query against Metabase or Matomo.

    Request body (JSON):
        source: "metabase", "matomo", "data_inclusion", "autometa_tables_db", "dashboard_storage"
            ("matometa_db" is a legacy alias) or "appli_monrecap"
        instance: Instance name — required for metabase/matomo only
        caller: "app" or "agent"

        # For Metabase:
        sql: SQL query string (with database_id)
        database_id: Metabase database ID
        card_id: Metabase card/question ID (alternative to sql)

        # For Matomo:
        method: Matomo API method (e.g., "VisitsSummary.get")
        params: Matomo API parameters dict

        # Optional:
        timeout: Request timeout in seconds (default 60)

    Returns:
        JSON with success, data, error, execution_time_ms
    """
    origin = request.headers.get("Origin")
    cors = cors_headers(origin)

    # Check origin
    if origin and origin not in CORS_ALLOWED_ORIGINS:
        return JSONResponse({"error": "Origin not allowed"}, status_code=403, headers=cors)

    try:
        data = await request.json()
    except ValueError, KeyError:
        data = None

    if not data:
        return JSONResponse({"error": "JSON body required"}, status_code=400, headers=cors)

    error = validate_query_request(data)
    if error:
        return JSONResponse({"error": error}, status_code=400, headers=cors)

    source = data["source"]
    instance = data.get("instance") or ""

    # execute_query is synchronous — run in threadpool
    result = await asyncio.to_thread(
        execute_query,
        source=source,
        instance=instance,
        caller=CallerType.APP,
        sql=data.get("sql"),
        database_id=data.get("database_id"),
        card_id=data.get("card_id"),
        method=data.get("method"),
        params=data.get("params"),
        timeout=coerce_timeout(data.get("timeout", 60)),
    )

    if not result.success:
        logger.warning(
            "api.query.failed",
            extra={
                "dashboard.slug": dashboard_slug(request.headers.get("Referer")),
                "query.source": source,
                "query.invalid_request": result.invalid_request,
            },
        )
        return JSONResponse(
            {
                "error": f"Requête {source} ({instance}) échouée : {result.error}",
                "execution_time_ms": result.execution_time_ms,
            },
            status_code=400 if result.invalid_request else 502,
            headers=cors,
        )

    return JSONResponse(
        jsonable_encoder({
            "success": True,
            "data": result.data,
            "execution_time_ms": result.execution_time_ms,
        }),
        status_code=200,
        headers=cors,
    )
