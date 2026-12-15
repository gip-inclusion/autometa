"""Le seul point d'entrée des tests pour « connecté en tant que », quel que soit le mode d'authentification."""

import base64
import json
import time

from itsdangerous import TimestampSigner
from starlette.middleware.sessions import SessionMiddleware

from web import config
from web.app import app


def session_cookie(session: dict, secret: str | None = None) -> dict:
    """L'en-tête d'un cookie de session signé comme l'application le signe, ou par un autre secret."""
    # Why: le secret est celui que l'application a reçu au démarrage ; un test qui recharge web.config en tire un autre.
    secret = secret or next(m.kwargs["secret_key"] for m in app.user_middleware if m.cls is SessionMiddleware)
    signed = TimestampSigner(secret).sign(base64.b64encode(json.dumps(session).encode()))
    return {"Cookie": f"autometa_session={signed.decode()}"}


def signed_in_as(email: str, name: str | None = None) -> dict:
    """Les en-têtes d'une requête faite par cette personne : la session en mode app, l'en-tête du proxy sinon."""
    if config.AUTH_MODE == "app":
        return session_cookie({"user": {"email": email, "name": name, "expires": time.time() + 3600}})
    return {"X-Forwarded-Email": email}
