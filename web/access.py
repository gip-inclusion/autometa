"""Qui peut faire quoi : la table « geste, chose → qui », lue par les routes ; ses règles servent aussi au magasin et à Slack."""

from collections.abc import Callable

from sqlalchemy import ColumnElement, exists, func, or_, true

from web import config
from web.models import Conversation, ConversationMember

RESTRICTED, SHARED, OPEN = "restricted", "shared", "open"
# Ce qui tient lieu de titre d'une conversation privée là où d'autres que ses membres lisent.
PRIVATE_TITLE = "Conversation privée"


class Refused(Exception):
    """La personne n'a pas le droit de faire ce geste ; `unreadable` quand elle ne peut pas non plus lire la conversation."""

    unreadable = False


def is_admin(email: str | None) -> bool:
    return email in config.ADMIN_USERS


def is_owner(conv, email: str | None) -> bool:
    return bool(email) and (conv.user_id or "").lower() == email.lower()


def is_guest(conv, email: str | None) -> bool:
    """Un membre qui n'est pas la propriétaire : ajouté par elle, ou entré en écrivant."""
    return bool(email) and email.lower() in conv.members


def is_member(conv, email: str | None) -> bool:
    return is_owner(conv, email) or is_guest(conv, email)


def can_read_as_anyone(conv, email: str | None) -> bool:
    """Ce que la personne lit sans être admin : c'est ce que montrent les listes, et ce que l'agent relit pour elle."""
    return conv.access != RESTRICTED or is_member(conv, email)


def alone(conv, email: str | None) -> bool:
    """La conversation est privée, à cette personne, sans autre membre : rien de ce qu'on y écrit n'est lu par d'autres."""
    return bool(conv) and conv.access == RESTRICTED and is_owner(conv, email) and not conv.members


def can_read(conv, email: str | None) -> bool:
    return can_read_as_anyone(conv, email) or is_admin(email)


def can_copy(conv, email: str | None) -> bool:
    """Qui duplique une conversation : qui la lit, sauf privée, que personne ne duplique pour l'instant."""
    return conv.access != RESTRICTED and can_read(conv, email)


def can_write(conv, email: str | None) -> bool:
    return conv.access == OPEN or is_member(conv, email)


def mention_adds(conv, email: str | None) -> bool:
    """Qui, en mentionnant une personne dans son message, en fait un membre : la propriétaire seule, pour l'instant."""
    return is_owner(conv, email)


def readable_by(email: str | None, *, as_admin: bool) -> ColumnElement[bool]:
    """Le filtre des conversations que cette personne peut lire, `can_read` ; sans `as_admin`, ce qu'une liste lui montre."""
    # Why: un admin lit tout par son lien, mais une liste ne lui montre les conversations privées des autres que s'il
    # le demande : sans cela, il y voit ce qu'il verrait sans être admin.
    if as_admin and is_admin(email):
        return true()
    if not email:
        return Conversation.access != RESTRICTED
    return or_(
        Conversation.access != RESTRICTED,
        func.lower(Conversation.user_id) == email.lower(),
        member_is(email),
    )


def member_is(email: str | None) -> ColumnElement[bool]:
    """Le filtre des conversations dont cette personne est membre sans en être la propriétaire : `is_guest`."""
    return exists().where(
        ConversationMember.conversation_id == Conversation.id, ConversationMember.email == (email or "").lower()
    )


def everyone(item, email: str | None) -> bool:
    """Sans session : les seules pages de connexion."""
    return True


def signed_in(item, email: str | None) -> bool:
    """Toute personne connectée, sans autre condition."""
    return bool(email)


def admin(item, email: str | None) -> bool:
    return is_admin(email)


def owner_or_admin(conv, email: str | None) -> bool:
    return is_owner(conv, email) or is_admin(email)


def flagger_or_admin(conv, email: str | None) -> bool:
    """Qui retire un signalement : la personne qui l'a posé, ou un admin."""
    return conv.flag_user_id is None or conv.flag_user_id == email or is_admin(email)


def reader_and_flagger_or_admin(conv, email: str | None) -> bool:
    """Qui retire un signalement, à condition de pouvoir lire la conversation."""
    return can_read(conv, email) and flagger_or_admin(conv, email)


# Les règles qui ne regardent que la personne : aucun objet n'est lu pour elles.
ABOUT_THE_PERSON = (everyone, signed_in, admin)

# Chaque route nomme une ligne de cette table (web/can.py) ; une route qui n'en nomme aucune ne répond à personne.
# `signed_in` sur un geste qui écrit ou supprime est une dette visible : aucune règle n'y distingue les personnes.
RULES: dict[tuple[str, str], Callable[..., bool]] = {
    ("enter", "site"): everyone,
    ("use", "site"): signed_in,
    ("list", "conversation"): signed_in,
    ("create", "conversation"): signed_in,
    ("read", "conversation"): can_read,
    ("copy", "conversation"): can_copy,
    ("write", "conversation"): can_write,
    ("share", "conversation"): is_owner,
    ("invite", "conversation"): is_owner,
    ("uninvite", "conversation"): is_owner,
    ("leave", "conversation"): is_guest,
    # Why: demander l'accès est le geste de qui ne lit pas ; la route ne dit rien de la conversation à qui demande.
    ("request", "conversation"): signed_in,
    ("search", "user"): signed_in,
    ("delete", "conversation"): owner_or_admin,
    ("flag", "conversation"): can_read,
    ("unflag", "conversation"): reader_and_flagger_or_admin,
    ("review", "conversation"): admin,
    ("audit", "conversation"): admin,
    ("relaunch", "conversation"): admin,
    ("pin", "home"): admin,
    ("write", "favorite"): signed_in,
    ("read", "report"): signed_in,
    ("create", "report"): signed_in,
    ("write", "report"): signed_in,
    ("delete", "report"): signed_in,
    ("read", "dashboard"): signed_in,
    ("write", "dashboard"): signed_in,
    ("publish", "dashboard"): signed_in,
    ("read", "knowledge"): signed_in,
    ("read", "cron"): signed_in,
    ("write", "cron"): signed_in,
    ("run", "cron"): signed_in,
    ("read", "job"): signed_in,
    ("write", "job"): signed_in,
    ("run", "job"): signed_in,
    ("read", "agent"): signed_in,
    # Why: toute personne décide d'un envoi ; celle dont ce n'est pas l'agent est avertie avant (agent_delivery.warning).
    ("decide", "delivery"): signed_in,
    # Why: la proposition dit à qui elle est faite ; memories.decide refuse toute autre personne.
    ("decide", "memory"): signed_in,
    ("read", "source"): signed_in,
    ("read", "tag_manager"): signed_in,
    ("run", "query"): signed_in,
    ("preflight", "query"): everyone,
}
