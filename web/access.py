"""Qui est admin : la liste de configuration, lue ici seulement."""

from web import config


def is_admin(email: str | None) -> bool:
    return email in config.ADMIN_USERS
