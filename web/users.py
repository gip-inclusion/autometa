"""Les personnes connues d'Autometa : la table users, écrite par la seule fonction `seen`."""

import argparse
import re
import sys
import time

from sqlalchemy import Column, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from web.db import get_db
from web.helpers import utcnow
from web.models import Base, Conversation, User, UserFavorite

noted: dict[tuple, float] = {}


def seen(email: str | None, name: str | None = None, slack_id: str | None = None) -> None:
    """Note le passage d'une personne et ce qu'on apprend d'elle ; la même chose n'est écrite qu'une fois par heure."""
    email = (email or "").lower()
    # Why: sans domaine réel (« …@autometa », « admin@localhost »), c'est une identité de système, pas une personne.
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return
    known = (email, name, slack_id)
    if noted.get(known, 0) > time.monotonic():
        return
    if len(noted) >= 5000:
        noted.clear()
    now = utcnow()
    row = insert(User).values(email=email, name=name, slack_id=slack_id, first_seen_at=now, last_seen_at=now)
    with get_db() as session:
        if slack_id:
            # Why: un compte Slack qui change d'adresse arrive sous la nouvelle ; l'identifiant, unique, la suit.
            session.execute(update(User).where(User.slack_id == slack_id, User.email != email).values(slack_id=None))
        session.execute(
            row.on_conflict_do_update(
                index_elements=[User.email],
                set_={
                    "last_seen_at": now,
                    "name": func.coalesce(row.excluded.name, User.name),
                    "slack_id": func.coalesce(row.excluded.slack_id, User.slack_id),
                },
            )
        )
    noted[known] = time.monotonic() + 3600


def email_columns() -> list[Column]:
    """Chaque colonne que le modèle déclare comme portant l'adresse d'une personne."""
    return [column for table in Base.metadata.sorted_tables for column in table.columns if column.info.get("email")]


def rename(old: str, new: str) -> dict[str, int]:
    """Remplace une adresse par une autre partout sauf dans le texte des messages ; le nombre de lignes par colonne."""
    old, new = old.lower(), new.lower()
    with get_db() as session:
        left, kept = session.get(User, old), session.get(User, new)
        if left and kept:
            # Why: la personne est déjà revenue sous sa nouvelle adresse ; les deux lignes n'en font plus qu'une.
            slack_id = kept.slack_id or left.slack_id
            kept.first_seen_at = min(kept.first_seen_at, left.first_seen_at)
            kept.name = kept.name or left.name
            session.delete(left)
            session.flush()
            kept.slack_id = slack_id
        # Why: un favori que les deux adresses ont posé sur le même objet n'existe qu'une fois par personne.
        twin = aliased(UserFavorite)
        session.execute(
            delete(UserFavorite).where(
                func.lower(UserFavorite.user_id) == old,
                select(twin.id)
                .where(twin.user_id == new, twin.item_type == UserFavorite.item_type)
                .where(twin.item_id == UserFavorite.item_id)
                .exists(),
            )
        )
        renamed = {
            f"{column.table.name}.{column.name}": session.execute(
                update(column.table).where(func.lower(column) == old).values({column.name: new})
            ).rowcount
            for column in email_columns()
        }
        waiting = 0
        for conv in session.scalars(select(Conversation).where(Conversation.pending_messages.is_not(None))):
            # Why: une file vidée reste en base un « null » de JSON, que le filtre SQL ne retient pas.
            theirs = [e for e in conv.pending_messages or [] if (e.get("author") or "").lower() == old]
            if theirs:
                conv.pending_messages = [
                    {**entry, "author": new} if entry in theirs else entry for entry in conv.pending_messages
                ]
                waiting += len(theirs)
        return renamed | {"conversations.pending_messages": waiting}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m web.users")
    commands = parser.add_subparsers(dest="command", required=True)
    renaming = commands.add_parser("rename", help="remplace une adresse par une autre dans toutes les colonnes")
    renaming.add_argument("old")
    renaming.add_argument("new")
    args = parser.parse_args(argv)
    for column, count in rename(args.old, args.new).items():
        print(f"{column}: {count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
