"""Fenêtres de limite d'usage des moteurs d'agent, partagées par tous les workers via Redis."""

import argparse
import logging
from datetime import timedelta
from typing import Annotated

import redis
from pydantic import AwareDatetime, BaseModel, Field, ValidationError, WrapValidator

from web import config, redis_conn
from web.helpers import utcnow

logger = logging.getLogger(__name__)

USAGE_KEY = "autometa:usage:cli"


def limit_key(backend: str) -> str:
    return f"autometa:limit:{backend}"


def backend_is_limited(backend: str) -> bool:
    """Le moteur est dans sa fenêtre de limite d'usage — l'appeler ne ferait qu'attendre les retries."""
    # Why: client synchrone jetable — ces appels partent de threads démons sans boucle asyncio,
    # et emprunter le pool async du runner depuis une autre boucle le corromprait.
    try:
        with redis.Redis.from_url(
            config.REDIS_URL, decode_responses=True, socket_timeout=redis_conn.SOCKET_TIMEOUT
        ) as client:
            return bool(client.exists(limit_key(backend)))
    except redis.RedisError as exc:
        logger.warning("Lecture de l'état de limite impossible pour %s : %s", backend, exc)
        return False


class Window(BaseModel):
    """Une fenêtre d'usage de l'abonnement Claude : la part consommée (1 = pleine) et l'heure de remise à zéro."""

    # Why: au-delà de 1 la fenêtre est dépassée, ce qui doit se voir ; au-delà de 2, ce n'est plus une part.
    utilization: float = Field(ge=0, le=2)
    resets_at: AwareDatetime = Field(alias="resetsAt")

    @property
    def is_over(self) -> bool:
        return self.resets_at <= utcnow()


def readable_or_none(value, validate) -> Window | None:
    """La fenêtre, ou rien si elle est illisible : l'autre reste utilisable."""
    try:
        return validate(value)
    except ValidationError as exc:
        logger.warning("Fenêtre d'usage de Claude illisible : %s", exc)
        return None


class Usage(BaseModel):
    """L'usage du compte Claude au dernier relevé ; vide tant qu'aucun relevé n'est disponible."""

    taken_at: AwareDatetime | None = None
    five_hour: Annotated[Window | None, WrapValidator(readable_or_none)] = None
    seven_day: Annotated[Window | None, WrapValidator(readable_or_none)] = None
    limited_until: AwareDatetime | None = None


def record_usage(event: dict) -> None:
    """Garde les fenêtres d'usage annoncées par un `rate_limit_event` de Claude Code."""
    info = event.get("rate_limit_info")
    windows = info.get("unifiedWindows") if isinstance(info, dict) else None
    if not isinstance(windows, dict):
        logger.warning("Relevé d'usage de Claude sans fenêtres")
        return
    usage = Usage(taken_at=utcnow(), five_hour=windows.get("five_hour"), seven_day=windows.get("seven_day"))
    if not (usage.five_hour or usage.seven_day):
        return
    try:
        with redis.Redis.from_url(config.REDIS_URL, socket_timeout=redis_conn.SOCKET_TIMEOUT) as client:
            client.set(USAGE_KEY, usage.model_dump_json(by_alias=True))
    except redis.RedisError as exc:
        logger.warning("Relevé d'usage de Claude non gardé : %s", exc)


def claude_usage() -> Usage:
    """Le dernier relevé d'usage du compte Claude, et l'heure de reprise si sa limite est atteinte."""
    try:
        # Why: lu au rendu d'une page, qui ne doit pas attendre un Redis muet.
        with redis.Redis.from_url(config.REDIS_URL, decode_responses=True, socket_timeout=0.5) as client:
            reading, limit_ms = client.pipeline().get(USAGE_KEY).pttl(limit_key("cli")).execute()
    except redis.RedisError as exc:
        logger.warning("Lecture de l'usage de Claude impossible : %s", exc)
        return Usage()
    try:
        usage = Usage.model_validate_json(reading or "{}")
    except ValidationError as exc:
        logger.warning("Relevé d'usage de Claude illisible : %s", exc)
        usage = Usage()
    if limit_ms > 0:
        # Why: arrondi à la seconde, sinon une reprise à 0 h 40 se lirait 0 h 39.
        usage.limited_until = (utcnow() + timedelta(milliseconds=limit_ms + 500)).replace(microsecond=0)
    return usage


def main(argv: list[str] | None = None) -> None:
    """Simule ou lève la limite d'un moteur, pour tester la bascule ou sortir d'un faux positif."""
    parser = argparse.ArgumentParser(prog="python -m web.engine_limits")
    parser.add_argument("action", choices=("simulate", "clear"))
    parser.add_argument("backend")
    parser.add_argument("--seconds", type=int, default=600)
    args = parser.parse_args(argv)
    with redis.Redis.from_url(config.REDIS_URL, decode_responses=True) as client:
        if args.action == "simulate":
            client.set(limit_key(args.backend), "1", ex=args.seconds)
        else:
            client.delete(limit_key(args.backend))


if __name__ == "__main__":
    main()
