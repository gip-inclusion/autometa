"""Connexion par Autometa : aller chez le fournisseur d'identité, en revenir, ouvrir et fermer la session."""

import logging
import re
import time
from functools import cache

import httpx
from authlib.integrations.base_client import OAuthError
from authlib.integrations.starlette_client import OAuth, StarletteOAuth2App
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from joserfc.errors import JoseError

from web import config, identity, users
from web.can import can
from web.deps import templates
from web.helpers import sanitize_for_log

logger = logging.getLogger(__name__)


def app_mode_only() -> None:
    """Derrière oauth2-proxy ces adresses n'existent pas : c'est lui qui connecte."""
    if config.AUTH_MODE != "app":
        raise HTTPException(status_code=404)


router = APIRouter(dependencies=[Depends(app_mode_only)])


@cache
def provider() -> StarletteOAuth2App:
    """Le client OIDC ; il lit la description du fournisseur et ses clés à la première connexion."""
    return OAuth().register(
        "oidc",
        client_id=config.OIDC_CLIENT_ID,
        client_secret=config.OIDC_CLIENT_SECRET,
        server_metadata_url=f"{config.OIDC_ISSUER_URL.rstrip('/')}/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256", "timeout": 10},
    )


def message(request: Request, status: int, title: str, text: str, retry: str) -> Response:
    return templates.TemplateResponse(
        request, "login_message.html", {"title": title, "text": text, "retry": retry}, status_code=status
    )


def unreachable(request: Request) -> Response:
    return message(
        request,
        502,
        "Connexion indisponible",
        "Le service de connexion ne répond pas. Réessayez dans un instant.",
        "Réessayer",
    )


@router.get("/login", dependencies=[can("enter", "site")])
async def login(request: Request, wanted: str = Query("/", alias="next")):
    # Why: seule une adresse de ce site est suivie au retour ; « //hôte », « /\hôte » ou un caractère
    # de contrôle, que le navigateur retire, en sortiraient. Bornée à 1 Ko : le cookie de session qui la garde
    # jusqu'au retour, avec l'état de la connexion, doit tenir dans les 4 Ko qu'un navigateur accepte.
    local = re.fullmatch(r"/(?![/\\])[^\\\x00-\x20]{0,1023}", wanted)
    request.session["next"] = wanted if local else "/"
    try:
        return await provider().authorize_redirect(request, config.OIDC_REDIRECT_URL)
    except httpx.HTTPError:
        logger.exception("Fournisseur d'identité injoignable au départ de la connexion")
        return unreachable(request)


@router.get("/oauth2/callback", dependencies=[can("enter", "site")])
async def callback(request: Request):
    wanted = request.session.pop("next", "/")
    try:
        token = await provider().authorize_access_token(
            request,
            claims_options={
                "iss": {"essential": True, "value": config.OIDC_ISSUER_URL},
                "aud": {"essential": True, "value": config.OIDC_CLIENT_ID},
            },
        )
    except httpx.HTTPError:
        logger.exception("Fournisseur d'identité injoignable au retour de la connexion")
        return unreachable(request)
    except OAuthError, JoseError:
        logger.warning("Retour de connexion refusé", exc_info=True)
        return message(
            request,
            400,
            "La connexion n'a pas abouti",
            "Le retour du service de connexion n'a pas pu être vérifié.",
            "Recommencer",
        )
    claims = token.get("userinfo") or {}
    email = (claims.get("email") or "").lower()
    # Why: comme oauth2-proxy, une adresse que le fournisseur dit non vérifiée n'entre pas.
    if claims.get("email_verified") in (False, "false") or not identity.well_formed(email):
        logger.warning("Connexion refusée, adresse non vérifiée ou mal formée : %s", sanitize_for_log(email))
        request.session.pop("user", None)
        return message(
            request,
            403,
            "Accès refusé",
            "Cette adresse n'a pas accès à Autometa. Si c'est une erreur, demandez à l'équipe de vous y ajouter.",
            "Essayer avec un autre compte",
        )
    name = claims.get("name") or None
    await run_in_threadpool(users.seen, email, name)
    request.session.clear()
    request.session["user"] = {"email": email, "name": name, "expires": time.time() + config.SESSION_SECONDS}
    return RedirectResponse(wanted, status_code=303)


@router.post("/logout", dependencies=[can("enter", "site")])
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/logout", status_code=303)


@router.get("/logout", dependencies=[can("enter", "site")])
def logged_out(request: Request):
    return message(
        request, 200, "Vous êtes déconnecté", "Votre session Autometa est fermée sur ce navigateur.", "Se reconnecter"
    )
