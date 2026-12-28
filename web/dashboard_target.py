"""La cible d'une demande : le tableau de bord que l'agent peut modifier, ouvert par la personne ou choisi par l'agent."""

import json

from sqlalchemy import func, select

from lib.variants import list_variants
from web.database import store
from web.db import get_db
from web.models import Message, Turn
from web.stores.conversations import MEMBER_LINES, insert_message, lock_conversation
from web.stores.dashboards import NamedDashboard


class TargetHeld(ValueError):
    """Une autre cible est en place : c'est à la personne de dire si l'on en change."""


def aimed(conv_id: str) -> list[tuple[str, dict]]:
    """Les tableaux partis avec les questions du tour en cours et les choix de l'agent, du plus ancien au plus récent."""
    with get_db() as session:
        # Why: des messages en attente partent ensemble en un tour ; entre ses questions, rien d'autre que ce qui les suit.
        question = select(func.max(Message.id)).where(Message.conversation_id == conv_id, Message.type == "user")
        before = select(func.coalesce(func.max(Message.id), 0)).where(
            Message.conversation_id == conv_id,
            Message.id < question.scalar_subquery(),
            Message.type.not_in(("user", "dashboard_context", "slack_context", *MEMBER_LINES)),
        )
        # Why: un tour qui échoue avant de jouer n'écrit rien dans le fil ; seule sa ligne dit que sa question n'est plus en cours.
        answered = select(func.coalesce(func.max(Turn.question_id), 0)).where(
            Turn.conversation_id == conv_id, Turn.question_id < question.scalar_subquery()
        )
        first = select(func.min(Message.id)).where(
            Message.conversation_id == conv_id,
            Message.type == "user",
            Message.id > func.greatest(before.scalar_subquery(), answered.scalar_subquery()),
        )
        found = session.execute(
            select(Message.type, Message.content)
            .where(
                Message.conversation_id == conv_id,
                Message.id > first.scalar_subquery(),
                Message.type.in_(("dashboard_context", "dashboard_target")),
            )
            .order_by(Message.id)
        ).all()
    return [(kind, json.loads(content)) for kind, content in found]


def targets(conv_id: str) -> list[str]:
    """Les slugs que vise le tour en cours : ceux que l'agent a choisis, sinon les tableaux partis avec ses questions."""
    of_turn = aimed(conv_id)
    chosen = [told["dashboards"] for kind, told in of_turn if kind == "dashboard_target"]
    if chosen:
        return [each["slug"] for each in chosen[-1]]
    return list(dict.fromkeys(told["slug"] for _, told in of_turn))


def choose(conv_id: str, slugs: list[str], replace: bool = False, by_variant: bool = False) -> None:
    """Fait de ces tableaux la cible de la demande, `by_variant` s'ils vont avoir des déclinaisons ; refuse d'en écarter une autre sans `replace`."""
    known = store.name_dashboards(slugs)
    if unknown := [slug for slug in slugs if slug not in known]:
        raise ValueError(f"tableau de bord inconnu : {', '.join(unknown)}")
    with get_db() as session:
        # Why: deux scripts lancés ensemble liraient chacun la cible d'avant l'autre.
        conv = lock_conversation(session, conv_id)
        held = targets(conv_id)
        if conv is None or set(slugs) <= set(held):
            return
        created = {told.get("created") for _, told in aimed(conv_id)}
        # Why: un tableau que la demande vient de créer ne dit pas lequel elle vise ; il reste modifiable à côté.
        joined = not replace and set(held) <= created
        if held and not replace and not joined:
            shown = ", ".join(f"« {named.title} » ({slug})" for slug, named in store.name_dashboards(held).items())
            raise TargetHeld(
                f"la cible de cette conversation est {shown}. Ne rien modifier : demander à la personne si elle veut "
                "passer à l'autre tableau, et ne relancer avec --replace-target qu'après son oui, dans un message "
                "ultérieur"
            )
        kept = store.name_dashboards(held) if joined else {}
        chosen = [
            described(named, by_variant and slug in known or bool(list_variants(slug)))
            for slug, named in {**kept, **known}.items()
        ]
        told = {"dashboards": chosen, **({"chosen": slugs} if kept else {})}
        insert_message(session, conv, "dashboard_target", json.dumps(told, ensure_ascii=False))


def described(dashboard: NamedDashboard, by_variant: bool) -> dict:
    """Un tableau tel que le message de la cible le garde ; `by_variant` si sa page ne montre rien sans déclinaison."""
    return {"slug": dashboard.slug, "title": dashboard.title, **({"by_variant": True} if by_variant else {})}


def add_created(conv_id: str, slug: str, by_variant: bool = False) -> None:
    """Ajoute un tableau tout juste créé à la cible de la demande, dont le message dit qu'il est le nouveau."""
    with get_db() as session:
        conv = lock_conversation(session, conv_id)
        if conv is None:
            return
        slugs = [*targets(conv_id), slug]
        named = store.name_dashboards(slugs)
        chosen = [described(named[each], by_variant and each == slug) for each in slugs if each in named]
        content = json.dumps({"dashboards": chosen, "created": slug}, ensure_ascii=False)
        insert_message(session, conv, "dashboard_target", content)
