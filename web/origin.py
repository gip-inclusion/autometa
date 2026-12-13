"""La garde d'origine : une requête qui écrit vient d'une page de l'application, pas d'un autre site."""

import logging
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse

from web import config
from web.helpers import sanitize_for_log

logger = logging.getLogger(__name__)


def own(request: Request) -> bool:
    """Vrai quand la requête vient de l'application elle-même, ou d'un appelant qui n'est pas un navigateur."""
    headers = request.headers
    site, origin = headers.get("sec-fetch-site"), headers.get("origin")
    if site is not None:
        return site == "same-origin"
    if origin is not None:
        return urlparse(origin).netloc == headers.get("host")
    # Why: tout navigateur joint Origin à une écriture venue d'un autre site ; sans cookie ni Authorization,
    # la requête ne porte en plus rien qu'un autre site puisse détourner.
    return "cookie" not in headers and "authorization" not in headers


def allowed(request: Request) -> bool:
    """Une écriture n'est admise que de sa propre origine, ou d'une origine que /api/query admet par CORS."""
    if request.method not in ("POST", "PUT", "PATCH", "DELETE") or own(request):
        return True
    return request.url.path == "/api/query" and request.headers.get("origin") in config.CORS_ALLOWED_ORIGINS


async def middleware(request: Request, call_next):
    if allowed(request):
        return await call_next(request)
    logger.warning("Écriture refusée, venue d'une autre origine : %s", sanitize_for_log(request.url.path))
    return JSONResponse({"detail": "requête venue d'une autre origine"}, status_code=403)
