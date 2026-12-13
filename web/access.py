"""Qui lit et qui écrit une conversation : la règle, sur une conversation en main ou en filtre SQL."""

from sqlalchemy import ColumnElement, func, or_, true

from web import config
from web.models import Conversation

RESTRICTED, SHARED, OPEN = "restricted", "shared", "open"


def is_admin(email: str | None) -> bool:
    return email in config.ADMIN_USERS


def is_owner(conv, email: str | None) -> bool:
    return bool(email) and (conv.user_id or "").lower() == email.lower()


def can_read(conv, email: str | None) -> bool:
    return conv.access != RESTRICTED or is_owner(conv, email) or is_admin(email)


def can_write(conv, email: str | None) -> bool:
    return conv.access == OPEN or is_owner(conv, email)


def readable_by(email: str | None) -> ColumnElement[bool]:
    """Le filtre des conversations que cette personne peut lire : la même règle que `can_read`."""
    if is_admin(email):
        return true()
    return or_(Conversation.access != RESTRICTED, func.lower(Conversation.user_id) == (email or "").lower())
