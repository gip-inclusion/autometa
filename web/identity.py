"""Qui fait la requête : l'en-tête posé par oauth2-proxy ou la session ouverte à la connexion, selon AUTH_MODE."""

import time
from collections.abc import Callable
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from web import config


class LoginRequired(Exception):
    """Une requête sans personne connectée a demandé autre chose qu'une route publique."""


def public(endpoint: Callable) -> Callable:
    """Ouvre une route à tout le monde ; sans cette marque, une route exige une personne connectée."""
    endpoint.public = True
    return endpoint


def well_formed(email: str) -> bool:
    """Vrai pour une adresse d'un seul arobase, avec quelque chose de chaque côté."""
    local, _, domain = email.rpartition("@")
    return bool(local and domain) and "@" not in local


def signed_in(session: dict) -> dict | None:
    """La personne d'une session, tant que celle-ci n'a pas expiré."""
    user = session.get("user")
    if user and user["expires"] > time.time():
        return user
    return None


def email(request: Request) -> str | None:
    """L'adresse de la personne qui fait la requête ; en mode app, aucun en-tête n'est lu."""
    if config.AUTH_MODE == "app":
        user = signed_in(request.session)
        return user and user["email"]
    return (request.headers.get("X-Forwarded-Email") or config.DEFAULT_USER).lower()


def log_user(request: Request) -> str | None:
    """L'identité notée dans les journaux, jamais lue pour décider d'un accès."""
    if config.AUTH_MODE == "app":
        return email(request)
    # Why: X-Forwarded-User n'est fiable que parce qu'oauth2-proxy le pose.
    return request.headers.get("X-Forwarded-User")


def require_user(request: Request) -> None:
    """La porte de toutes les routes de l'application : fermée en mode app, sauf route marquée `public`."""
    if config.AUTH_MODE != "app" or getattr(request.scope.get("endpoint"), "public", False):
        return
    if not signed_in(request.session):
        raise LoginRequired


def refuse(request: Request, exc: LoginRequired) -> Response:
    """Une page demandée par un navigateur part vers la connexion ; tout le reste reçoit un 401."""
    if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
        # Why: l'adresse telle que le navigateur l'a écrite ; décodée, un %20 serait refusé et un %2F, %3F ou %23
        # mènerait ailleurs.
        raw, query = request.scope["raw_path"], request.scope["query_string"]
        wanted = raw + b"?" + query if query else raw
        return RedirectResponse(f"/login?next={quote(wanted, safe='')}", status_code=303)
    # Why: htmx recharge la page sur cet en-tête, et la page rechargée part vers la connexion.
    return JSONResponse({"error": "Connexion requise"}, status_code=401, headers={"HX-Refresh": "true"})


class SessionOnly:
    """Un montage échappe aux dépendances de l'application : il demande lui-même la session en mode app."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if config.AUTH_MODE == "app" and not signed_in(scope.get("session") or {}):
            await JSONResponse({"error": "Connexion requise"}, status_code=401)(scope, receive, send)
            return
        await self.app(scope, receive, send)
