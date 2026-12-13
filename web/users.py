"""Les personnes connues d'Autometa : la table users, écrite par la seule fonction `seen`."""

import re
import time

from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert

from web.db import get_db
from web.helpers import utcnow
from web.models import User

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
