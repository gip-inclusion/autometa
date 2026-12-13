"""Comment une route nomme sa ligne de la table d'accès : `can("write", "conversation")`, jugé avant la route."""

from fastapi import Depends, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from sqlalchemy import select

from web import access, identity
from web.database import store
from web.db import get_db
from web.deps import templates
from web.helpers import validate_conv_id
from web.models import Agent, AgentDelivery, AgentRun

REFUSED = "Vous n'avez pas accès. Demandez-le à une personne qui l'a, ou à un admin."


# Why: le refus est celui de la règle, levé aussi hors d'une requête (web.sharing) ; les routes le lisent ici.
Refused = access.Refused


def delivery(delivery_id: str):
    """Le propriétaire de l'agent d'un envoi."""
    if not delivery_id.isdecimal():
        return None
    with get_db() as session:
        return session.execute(
            select(Agent.owner_email)
            .join(AgentRun, AgentRun.agent_id == Agent.id)
            .join(AgentDelivery, AgentDelivery.run_id == AgentRun.id)
            .where(AgentDelivery.id == int(delivery_id))
        ).first()


def conversation(conv_id: str):
    # Why: un identifiant mal formé ne désigne rien ; il n'est pas donné à la base.
    return store.get_conversation(conv_id, include_messages=False) if validate_conv_id(conv_id) else None


# Les choses dont la règle regarde l'objet : le paramètre de l'adresse qui le désigne, et comment le lire.
ITEMS = {"conversation": ("conv_id", conversation), "delivery": ("delivery_id", delivery)}


class Can:
    """Juge une ligne de la table pour la requête ; rend l'objet lu, ou rien quand la règle n'en regarde pas."""

    def __init__(self, action: str, kind: str):
        self.pair = (action, kind)
        self.rule = access.RULES[self.pair]

    def __call__(self, request: Request):
        if self.rule is access.everyone:
            return None
        email = identity.email(request)
        if not email:
            raise identity.LoginRequired
        if self.rule in access.ABOUT_THE_PERSON:
            item = None
        else:
            param, read = ITEMS[self.pair[1]]
            item = read(request.path_params[param])
            # Why: un objet absent n'est refusé à personne ; la route répond « introuvable » comme elle l'entend.
            if item is None:
                return None
        if not self.rule(item, email):
            refusal = Refused()
            # Why: une règle qui ne regarde que la personne ne lit aucun objet ; rien ne dit alors qu'il est illisible.
            readable = item is None or self.pair[1] != "conversation" or access.can_read(item, email)
            refusal.unreadable = not readable
            raise refusal
        return item


def can(action: str, kind: str):
    """La dépendance d'une route : `dependencies=[can(...)]`, ou `conv=can(...)` pour recevoir l'objet."""
    return Depends(Can(action, kind))


def declared(route: APIRoute) -> list[tuple[str, str]]:
    """Les lignes de la table que nomme une route."""
    return [d.call.pair for d in route.dependant.dependencies if isinstance(d.call, Can)]


def require_rule(request: Request) -> None:
    """La porte de l'application : une route qui ne nomme pas exactement une ligne de la table ne répond à personne."""
    if len(declared(request.scope["route"])) != 1:
        raise Refused


def refuse(request: Request, exc: Refused) -> Response:
    """Un refus dit qu'il en est un, sans dire à qui est l'objet ; celui d'une conversation propose d'en demander l'accès."""
    page = request.method == "GET" and "text/html" in request.headers.get("accept", "")
    if page and exc.unreadable:
        return templates.TemplateResponse(
            request, "refused.html", {"conv_id": request.path_params["conv_id"], "asked": None}, status_code=403
        )
    if page:
        return templates.TemplateResponse(
            request,
            "login_message.html",
            {"title": "Accès refusé", "text": REFUSED, "retry": "Revenir à l'accueil", "href": "/"},
            status_code=403,
        )
    headers = {}
    if exc.unreadable and request.method == "GET" and request.headers.get("HX-Boosted"):
        # Why: un lien suivi sans recharger la page (htmx) ne montrerait rien d'un refus ; il part vers sa page.
        headers = {"HX-Redirect": request.url.path}
    elif exc.unreadable:
        # Why: la page de qui ne lit plus la conversation n'a plus rien à y faire ; htmx et `fetch` (utils.js) la
        # rechargent sur cet en-tête, et la page rechargée est celle du refus.
        headers = {"HX-Refresh": "true"}
    return JSONResponse({"error": REFUSED}, status_code=403, headers=headers)
