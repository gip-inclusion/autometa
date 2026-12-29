"""Ce que partagent les tests de la mémoire : l'agent qui lance le skill dans un tour, et les souvenirs en base."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from skills.my_memory.scripts import memory as cli
from web.database import store
from web.db import get_db
from web.helpers import utcnow
from web.models import Memory, MemoryProposal
from web.stores.turns import CLEAN

ALICE, BOB, ADMIN = "alice@inclusion.gouv.fr", "bob@inclusion.gouv.fr", "boss@inclusion.gouv.fr"
ROLE = "Chargée de mission data au GIP"


def today():
    return datetime.now(ZoneInfo("Europe/Paris")).date()


def in_days(days: int) -> str:
    return (today() + timedelta(days=days)).isoformat()


class Desk:
    """L'agent au travail pour une personne : ce qu'elle écrit ouvre un tour, dans lequel il lance le skill."""

    def __init__(self, mocker, capsys):
        self.capsys, self.conv, self.who = capsys, None, None
        mocker.patch("web.config.agent_conversation_id", lambda: self.conv)
        mocker.patch("web.config.agent_user_email", lambda: self.who)
        self.model = mocker.patch("web.memories.generate_text", return_value='{"verdict": "new"}')

    def says(self, text: str, who: str = ALICE, conv: str | None = None, from_slack: bool = False) -> str:
        if conv is None:
            conv = store.create_conversation(user_id=who).id
        store.close_turn(conv, CLEAN)
        assert store.start_turn(conv, text, who, from_slack=from_slack)
        self.conv, self.who = conv, who
        return conv

    def runs(self, *args) -> tuple[int, str]:
        self.capsys.readouterr()
        code = cli.main([str(arg) for arg in args])
        printed = self.capsys.readouterr()
        return code, printed.out + printed.err

    def adds(self, text: str = ROLE, *more, section: str = "who") -> dict:
        code, said = self.runs("add", "--section", section, "--text", text, *more)
        assert code == 0, said
        return json.loads(said)


def put(text: str, email: str = ALICE, section: str = "who", **given) -> int:
    """Un souvenir déjà en base, posé sans passer par les règles."""
    with get_db() as session:
        moment = given.pop("at", utcnow())
        memory = Memory(email=email, section=section, text=text, created_at=moment, updated_at=moment, **given)
        session.add(memory)
        session.flush()
        return memory.id


def held(email: str = ALICE) -> list[str]:
    with get_db() as session:
        return list(session.scalars(select(Memory.text).where(Memory.email == email).order_by(Memory.id)))


def proposals() -> list[tuple]:
    with get_db() as session:
        columns = (MemoryProposal.operation, MemoryProposal.memory_id, MemoryProposal.text, MemoryProposal.status)
        return [tuple(row) for row in session.execute(select(*columns).order_by(MemoryProposal.id))]
