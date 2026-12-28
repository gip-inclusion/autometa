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

    @property
    def percent(self) -> int:
        """La part consommée telle qu'on la montre, 100 au plus."""
        return min(round(self.utilization * 100), 100)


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

    @property
    def week_on_time(self) -> bool:
        """La semaine est remplie, mais moins vite que le temps ne passe : elle ne compte pas."""
        week = self.seven_day
        return bool(week and 0.70 <= week.utilization <= 1 - (week.resets_at - utcnow()) / timedelta(days=7))

    def filled(self, share: float) -> str | None:
        """Les fenêtres remplies au moins à `share`, avec leur part ; la semaine ne compte que si elle va plus vite que le temps."""
        if config.AGENT_BACKEND != "cli":
            return None
        windows = {"5 heures": self.five_hour, "semaine": None if self.week_on_time else self.seven_day}
        filled = [
            f"{name} à {w.percent} %" for name, w in windows.items() if w and not w.is_over and w.utilization >= share
        ]
        return ", ".join(filled) or None

    @property
    def holds_background(self) -> str | None:
        """Les fenêtres pour lesquelles l'audit et les autres travaux de fond attendent."""
        return self.filled(0.70)

    @property
    def opens_on_busy_model(self) -> str | None:
        """Les fenêtres pour lesquelles une conversation neuve démarre sur Sonnet ; limite atteinte, c'est le secours qui joue."""
        return None if self.limited_until else self.filled(0.85)


def record_usage(event: dict) -> None:
    """Garde les fenêtres d'usage annoncées par un `rate_limit_event` de Claude Code, sans baisser ni remplacer par la précédente une fenêtre en cours."""
    info = event.get("rate_limit_info")
    windows = info.get("unifiedWindows") if isinstance(info, dict) else None
    if not isinstance(windows, dict):
        logger.warning("Relevé d'usage de Claude sans fenêtres")
        return
    usage = Usage(taken_at=utcnow(), five_hour=windows.get("five_hour"), seven_day=windows.get("seven_day"))
    if not (usage.five_hour or usage.seven_day):
        return
    # Why: l'audit ne lit le relevé de son appel qu'à la fin de celui-ci ; il est alors plus vieux que celui des conversations.
    known = claude_usage()
    for name in ("five_hour", "seven_day"):
        old, new = getattr(known, name), getattr(usage, name)
        if not old:
            continue
        if not new:
            setattr(usage, name, None if old.is_over else old)
            continue
        # Why: l'heure annoncée pour une même fenêtre bouge d'une seconde d'un relevé à l'autre.
        tolerance = timedelta(minutes=1)
        ahead = old.resets_at - new.resets_at
        if ahead > tolerance or (ahead >= -tolerance and old.utilization > new.utilization):
            setattr(usage, name, old)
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


def background_hold() -> str | None:
    """Pourquoi le travail de fond sur Claude doit attendre ; rien s'il peut partir."""
    usage = claude_usage()
    if usage.limited_until:
        return "limite d'usage de Claude atteinte"
    return f"usage de Claude élevé ({usage.holds_background})" if usage.holds_background else None


def main(argv: list[str] | None = None) -> None:
    """Simule la limite d'un moteur, ou la lève et oublie son relevé d'usage, pour tester la bascule ou sortir d'un faux positif."""
    parser = argparse.ArgumentParser(prog="python -m web.engine_limits")
    parser.add_argument("action", choices=("simulate", "clear"))
    parser.add_argument("backend")
    parser.add_argument("--seconds", type=int, default=600)
    args = parser.parse_args(argv)
    with redis.Redis.from_url(config.REDIS_URL, decode_responses=True) as client:
        if args.action == "simulate":
            client.set(limit_key(args.backend), "1", ex=args.seconds)
        else:
            client.delete(limit_key(args.backend), *([USAGE_KEY] if args.backend == "cli" else []))


if __name__ == "__main__":
    main()
