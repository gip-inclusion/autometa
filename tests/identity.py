"""Le seul endroit où les tests disent « connecté en tant que », quel que soit le mode d'authentification."""

import base64
import json
import time

from itsdangerous import TimestampSigner
from starlette.middleware.sessions import SessionMiddleware

from web import config


def session_cookie(session: dict, secret: str | None = None) -> dict:
    """L'en-tête d'un cookie de session signé comme l'application le signe, ou par un autre secret."""
    # Why: importée ici, l'application n'est chargée que par les tests du mode app ; les parcours de navigateur,
    # qui ne connaissent d'elle que son adresse, lisent ce module sans la démarrer.
    from web.app import app  # noqa: PLC0415

    # Why: le secret est celui que l'application a reçu au démarrage ; un test qui recharge web.config en tire un autre.
    secret = secret or next(m.kwargs["secret_key"] for m in app.user_middleware if m.cls is SessionMiddleware)
    signed = TimestampSigner(secret).sign(base64.b64encode(json.dumps(session).encode()))
    return {"Cookie": f"autometa_session={signed.decode()}"}


def signed_in_as(email: str, name: str | None = None) -> dict:
    """Les en-têtes d'une requête faite par cette personne : la session en mode app, l'en-tête du proxy sinon."""
    if config.AUTH_MODE == "app":
        return session_cookie({"user": {"email": email, "name": name, "expires": time.time() + 3600}})
    return {"X-Forwarded-Email": email}


def signed_in(email: str) -> dict:
    """Les arguments d'une requête faite au nom de cette personne."""
    return {"headers": signed_in_as(email)}


def from_the_site(email: str) -> dict:
    """Les arguments d'une requête que la page du site fait au nom de cette personne : le navigateur dit d'où elle part."""
    return {"headers": signed_in_as(email) | {"Sec-Fetch-Site": "same-origin"}}
