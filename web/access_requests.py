"""Demander l'accès à une conversation privée : un message direct Slack à sa propriétaire, jamais nommée à qui demande."""

import asyncio
import logging

import httpx
from redis.exceptions import RedisError

from lib import slack
from web import config
from web.db import get_db
from web.models import User
from web.redis_conn import get_redis

logger = logging.getLogger(__name__)


def person(email: str) -> tuple[str | None, str | None]:
    """Le nom et l'identifiant Slack que `users` garde de cette personne."""
    with get_db() as session:
        known = session.get(User, email.lower())
        return (known.name, known.slack_id) if known else (None, None)


def inert(text: str) -> str:
    """Un texte choisi par une personne tel que Slack n'y lit ni mention ni lien."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def send(conv, asker: str) -> bool:
    """Écrit à la propriétaire que `asker` demande l'accès ; faux si rien n'est parti."""
    token = config.SLACK_BOT_TOKEN
    if not (config.ENV.messages_people and token and conv.user_id):
        logger.info("Demande d'accès à la conversation %s non envoyée : cette instance n'écrit à personne", conv.id)
        return False
    name, asker_id = person(asker)
    who = f"<@{asker_id}>" if asker_id else inert(name or asker.partition("@")[0])
    title = inert(conv.title or "Sans titre")
    text = (
        f"{who} demande l'accès à votre conversation privée « {title} ».\n"
        f"<{config.BASE_URL}/c/{conv.id}#partage|Ouvrir le partage> pour l'ajouter à ses membres."
    )
    try:
        owner_id = person(conv.user_id)[1] or slack.user_id_by_email(token, conv.user_id)
        if not owner_id:
            logger.info("Demande d'accès à la conversation %s non envoyée : propriétaire inconnue de Slack", conv.id)
            return False
        return bool(slack.post_message(token, owner_id, text))
    except (httpx.HTTPError, ValueError) as error:
        logger.warning("Demande d'accès à la conversation %s non envoyée : %s", conv.id, error)
        return False


async def ask(conv, asker: str) -> bool:
    """Prévient la propriétaire une fois par jour pour cette personne ; vrai si elle l'a été, à l'instant ou avant."""
    key = f"autometa:access-request:{conv.id}:{asker.lower()}"
    try:
        redis = await get_redis()
        if not await redis.set(key, "1", nx=True, ex=86400):
            return True
        sent = False
        try:
            sent = await asyncio.to_thread(send, conv, asker)
        finally:
            # Why: une demande qui n'est pas partie, refusée ou interrompue par une erreur, se refait sans attendre.
            if not sent:
                await redis.delete(key)
        return sent
    except (RedisError, OSError) as error:
        # Why: sans Redis, rien ne dit qu'une demande est déjà partie ; mieux vaut n'en envoyer aucune que deux.
        logger.warning("Demande d'accès à la conversation %s non envoyée, Redis injoignable : %s", conv.id, error)
        return False
