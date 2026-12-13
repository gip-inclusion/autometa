"""Les personnes connues d'Autometa : la table users, écrite par la seule fonction `seen`."""

import argparse
import hashlib
import json
import re
import sys
import time

from sqlalchemy import Column, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from web.db import get_db, within
from web.helpers import utcnow
from web.models import Base, Conversation, ConversationMember, User, UserFavorite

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
                    "first_seen_at": func.coalesce(User.first_seen_at, now),
                    "last_seen_at": now,
                    "name": func.coalesce(row.excluded.name, User.name),
                    "slack_id": func.coalesce(row.excluded.slack_id, User.slack_id),
                },
            )
        )
    noted[known] = time.monotonic() + 3600


def heard_of(email: str, name: str | None = None, slack_id: str | None = None, session: Session | None = None) -> None:
    """Note une personne qu'on apprend sans qu'elle soit venue : sans date de visite, et sans rien changer à qui est déjà là."""
    email = email.lower()
    if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        with within(session) as session:
            # Why: un compte Slack déjà tenu par une autre adresse y reste ; la personne entre quand même, avec son nom.
            if slack_id and session.scalar(select(User.email).where(User.slack_id == slack_id)):
                slack_id = None
            row = insert(User).values(email=email, name=name, slack_id=slack_id)
            session.execute(row.on_conflict_do_nothing(index_elements=[User.email]))


def email_columns() -> list[Column]:
    """Chaque colonne que le modèle déclare comme portant l'adresse d'une personne."""
    return [column for table in Base.metadata.sorted_tables for column in table.columns if column.info.get("email")]


def rename(old: str, new: str) -> dict[str, int]:
    """Remplace une adresse par une autre partout sauf dans le texte des messages ; le nombre de lignes par colonne."""
    old, new = old.lower(), new.lower()
    with get_db() as session:
        left, kept = session.get(User, old), session.get(User, new)
        if left and kept and left is not kept:
            # Why: la personne est déjà revenue sous sa nouvelle adresse ; les deux lignes n'en font plus qu'une.
            slack_id = kept.slack_id or left.slack_id
            kept.first_seen_at = min(filter(None, (kept.first_seen_at, left.first_seen_at)), default=None)
            kept.last_seen_at = max(filter(None, (kept.last_seen_at, left.last_seen_at)), default=None)
            kept.name = kept.name or left.name
            session.delete(left)
            session.flush()
            kept.slack_id = slack_id
        # Why: un favori posé sur le même objet sous plusieurs graphies n'existe qu'une fois par personne ; celui de
        # la nouvelle adresse reste.
        ranked = (
            select(
                UserFavorite.id,
                func
                .row_number()
                .over(
                    partition_by=(UserFavorite.item_type, UserFavorite.item_id),
                    order_by=(UserFavorite.user_id != new, UserFavorite.id),
                )
                .label("rank"),
            )
            .where(or_(func.lower(UserFavorite.user_id) == old, UserFavorite.user_id == new))
            .subquery()
        )
        session.execute(delete(UserFavorite).where(UserFavorite.id.in_(select(ranked.c.id).where(ranked.c.rank > 1))))
        # Why: de même, membre d'une conversation sous ses deux adresses, la personne ne l'est qu'une fois.
        twin_member = aliased(ConversationMember)
        session.execute(
            delete(ConversationMember).where(
                ConversationMember.email == old,
                select(twin_member.email)
                .where(twin_member.email == new, twin_member.conversation_id == ConversationMember.conversation_id)
                .exists(),
            )
        )
        renamed = {
            f"{column.table.name}.{column.name}": session.execute(
                update(column.table).where(func.lower(column) == old).values({column.name: new})
            ).rowcount
            for column in email_columns()
        }
        # Why: membre sous une adresse d'une conversation qu'elle possède sous l'autre, elle n'en est que la propriétaire.
        session.execute(
            delete(ConversationMember).where(
                ConversationMember.email == new,
                select(Conversation.id)
                .where(Conversation.id == ConversationMember.conversation_id, func.lower(Conversation.user_id) == new)
                .exists(),
            )
        )
        waiting = 0
        for conv in session.scalars(select(Conversation).where(Conversation.pending_messages.is_not(None))):
            # Why: une file vidée reste en base un « null » de JSON, que le filtre SQL laisse passer.
            theirs = [e for e in conv.pending_messages or [] if (e.get("author") or "").lower() == old]
            if theirs:
                conv.pending_messages = [
                    {**entry, "author": new} if entry in theirs else entry for entry in conv.pending_messages
                ]
                waiting += len(theirs)
        return renamed | {"conversations.pending_messages": waiting}


def fill_from_slack(people: list[list]) -> int:
    """Remplit les noms et identifiants Slack encore vides, d'après (empreinte SHA-256 de l'adresse, identifiant, nom)."""
    found = {digest: (slack_id, name) for digest, slack_id, name in people}
    filled = 0
    with get_db() as session:
        taken = set(session.scalars(select(User.slack_id).where(User.slack_id.is_not(None))))
        for user in session.scalars(select(User)):
            slack_id, name = found.get(hashlib.sha256(user.email.encode()).hexdigest(), (None, None))
            # Why: un identifiant déjà porté par une autre ligne y reste ; il est unique.
            slack_id = None if slack_id in taken else slack_id
            if (name and not user.name) or (slack_id and not user.slack_id):
                user.name, user.slack_id = user.name or name, user.slack_id or slack_id
                taken.add(user.slack_id)
                filled += 1
    return filled


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m web.users")
    commands = parser.add_subparsers(dest="command", required=True)
    renaming = commands.add_parser("rename", help="remplace une adresse par une autre dans toutes les colonnes")
    renaming.add_argument("old")
    renaming.add_argument("new")
    filling = commands.add_parser("fill-from-slack", help="remplit les noms et identifiants Slack vides")
    filling.add_argument("people", nargs="?", help="liste JSON de [empreinte, identifiant, nom] ; lue sur stdin sinon")
    args = parser.parse_args(argv)
    if args.command == "rename":
        for column, count in rename(args.old, args.new).items():
            print(f"{column}: {count}")
    else:
        print(f"{fill_from_slack(json.loads(args.people or sys.stdin.read()))} personnes complétées")
    return 0


if __name__ == "__main__":
    sys.exit(main())
