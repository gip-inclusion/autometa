"""Ce qui a changé depuis le tour précédent, dit au moteur qui reprend sa session, avec le vrai runner et la vraie base."""

import asyncio
from datetime import datetime, timedelta

import fakeredis
import fakeredis.aioredis
import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from tests.conftest import truncate_all_tables
from web import access
from web.agents.fake import FakeBackend
from web.database import store
from web.db import get_db
from web.helpers import DISPLAY_TZ
from web.runner import Running, TaskRunner
from web.stores.turns import CLEAN

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ALICE, BOB = "alice@example.com", "bob@example.com"
NOON = datetime(2026, 12, 15, 12, 0, tzinfo=DISPLAY_TZ)
WRITER = "- Le message qui suit est écrit par {} : c'est maintenant l'utilisateur courant."
TODAY = "- Nous sommes maintenant le mardi 15 décembre 2026."


@pytest.fixture
def sends(mocker, tmp_path):
    """Les tours demandés au moteur, qui répond sans modèle et reprend toute session."""
    truncate_all_tables()
    new_redis = lambda: fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)  # noqa: E731
    mocker.patch("web.runner.get_redis", side_effect=new_redis)
    mocker.patch("web.runner.config.AGENT_BACKEND", "cli")
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "cli-ollama")
    mocker.patch("web.runner.session_sync").get_session_path.return_value = tmp_path
    mocker.patch("web.changes.now_local", return_value=NOON)
    mocker.patch("web.changes.utcnow", return_value=NOON)
    backend = FakeBackend()
    mocker.patch("web.runner.get_agent", return_value=backend)
    yield mocker.spy(backend, "send_message")
    truncate_all_tables()


def sent_at(conv_id: str, at: datetime) -> None:
    """Fait comme si tout ce que contient la conversation datait de ce moment."""
    with get_db() as session:
        session.execute(
            text("update messages set timestamp = :at where conversation_id = :id"), {"at": at, "id": conv_id}
        )
        session.execute(
            text("update conversations set created_at = :at, updated_at = :at where id = :id"),
            {"at": at, "id": conv_id},
        )


def play() -> None:
    asyncio.run(TaskRunner()._run_turn(Running(store.take_turn("w"))))
    # Why: le magasin date à l'heure réelle ; ce qui vient d'être écrit l'est à l'heure du test.
    with get_db() as session:
        session.execute(
            text("update messages set timestamp = :at where timestamp > now() - interval '1 minute'"), {"at": NOON}
        )


def ask(conv_id: str, question: str = "Et ensuite ?", author: str = ALICE) -> None:
    store.submit_turn(conv_id, store.start_turn(conv_id, question, author).id, question)
    play()


def begun(ago: timedelta = timedelta(minutes=10), question: str = "Bonjour", **created) -> str:
    """Une conversation d'Alice dont un premier tour s'est joué il y a `ago`."""
    conv_id = store.create_conversation(user_id=ALICE, **created).id
    ask(conv_id, question)
    store.update_conversation(conv_id, access=access.OPEN)
    sent_at(conv_id, NOON - ago)
    return conv_id


def other(title: str | None, at: datetime = NOON - timedelta(hours=1), owner: str = ALICE, level=access.SHARED) -> str:
    conv_id = store.create_conversation(user_id=owner).id
    store.add_message(conv_id, "user", "Une question")
    store.update_conversation(conv_id, title=title, access=level)
    sent_at(conv_id, at)
    return conv_id


def received(sends) -> str:
    return sends.call_args.kwargs["message"]


def note(*changes: str, request: str = "Et ensuite ?") -> str:
    said = "\n".join(changes)
    return (
        "Note d'Autometa, pas de la personne qui écrit : ce qui a changé depuis le tour précédent.\n"
        f"{said}\nFin de la note d'Autometa. Le message reçu suit.\n\n{request}"
    )


def listing(*conversations: str) -> str:
    listed = "\n".join(f"  - {c}" for c in conversations)
    return (
        "- Autres conversations de l'utilisateur courant, ouvertes ou reprises depuis (date, lien, titre) :\n"
        f"{listed}\n"
        "  Si la demande touche l'un de ces sujets, `skills/conversation_history.py` permet d'y chercher."
    )


def test_when_nothing_changed_the_engine_receives_the_message_alone(sends):
    ask(begun())

    assert received(sends) == "Et ensuite ?"


def test_a_new_session_is_told_nothing(sends, mocker, tmp_path):
    begun(timedelta(days=2))
    assert received(sends) == "Bonjour"

    conv_id = begun(timedelta(days=2))
    mocker.patch("web.runner.session_sync").get_session_path.return_value = tmp_path / "lost.jsonl"
    ask(conv_id, author=BOB)

    assert received(sends) == "Et ensuite ?"


@pytest.mark.parametrize(
    "at, told",
    [
        (datetime(2026, 12, 15, 0, 5, tzinfo=DISPLAY_TZ), False),
        (datetime(2026, 12, 14, 23, 55, tzinfo=DISPLAY_TZ), True),
    ],
    ids=["same-day-in-paris", "day-before-in-paris"],
)
def test_the_day_is_told_when_it_is_no_longer_the_same_in_paris(sends, at, told):
    ask(begun(NOON - at))

    assert received(sends) == (note(TODAY) if told else "Et ensuite ?")


def test_each_change_of_writer_is_told_and_only_then(sends):
    conv_id = begun()
    heard = []
    for author in (BOB, BOB, ALICE):
        ask(conv_id, author=author)
        heard.append(received(sends))

    assert heard == [note(WRITER.format(BOB)), "Et ensuite ?", note(WRITER.format(ALICE))]


def test_the_note_stays_out_of_the_thread_and_the_title(sends):
    conv_id = begun()
    ask(conv_id, author=BOB)

    kept = store.get_conversation(conv_id)
    assert [m.content for m in kept.messages if m.type == "user"] == ["Bonjour", "Et ensuite ?"]
    assert kept.title == "Bonjour"


def test_a_copy_tells_who_writes_in_it(sends, mocker):
    mocker.patch("web.stores.conversations.session_sync.copy_session", return_value=True)
    copy = store.fork_conversation(begun(), BOB)

    ask(copy.id, author=BOB)

    assert received(sends) == note(WRITER.format(BOB))


def test_an_engine_is_told_who_writes_when_it_missed_someone_else_s_turn(sends, mocker):
    conv_id = begun()
    limited = mocker.patch("web.runner.is_limited", side_effect=lambda backend: backend == "cli")
    ask(conv_id, author=BOB)
    limited.side_effect = lambda backend: False
    ask(conv_id, author=ALICE)

    assert received(sends) == note(WRITER.format(ALICE))


def test_waiting_messages_of_someone_else_leave_with_one_note(sends):
    conv_id = begun()
    store.start_turn(conv_id, "Une longue question", ALICE)
    sent_at(conv_id, NOON)
    for content in ("Première", "Seconde"):
        store.queue_message(conv_id, content, BOB)
    store.set_engine_state(conv_id, "cli", seen_through=store.last_user_message_id(conv_id))
    store.close_turn(conv_id, CLEAN)
    play()

    assert received(sends) == note(WRITER.format(BOB), request="Seconde")
    assert [entry["content"] for entry in sends.call_args.kwargs["history"]] == ["Première"]


def test_a_question_asked_again_the_next_day_is_told_the_day(sends):
    conv_id = begun(timedelta(days=1), "[error] Bonjour")
    question = store.last_user_message_id(conv_id)
    store.restart_turn(conv_id, question, ALICE)
    store.submit_turn(conv_id, question, "Bonjour")
    play()

    assert received(sends) == note(TODAY, request="Bonjour")


def test_after_a_pause_the_writer_s_conversations_since_are_listed_newest_first(sends):
    resumed = other("Reprise", NOON - timedelta(days=30))
    conv_id = begun(timedelta(hours=3))
    before = other("D'avant", NOON - timedelta(hours=4))
    opened = other("Sur\ndeux lignes", NOON - timedelta(hours=2))
    other("D'une autre", owner=BOB)
    store.add_message(resumed, "user", "Suite")
    with get_db() as session:
        session.execute(
            text("update messages set timestamp = :at where content = 'Suite'"), {"at": NOON - timedelta(hours=1)}
        )
    # Why: un titre refait ou une épingle avance la date d'une conversation sans que personne l'ait reprise.
    store.update_conversation(before, title="D'avant, retitrée")

    ask(conv_id)

    assert received(sends) == note(
        listing(f"2026-12-15  /c/{resumed}  Reprise", f"2026-12-15  /c/{opened}  Sur deux lignes")
    )


def test_past_ten_conversations_the_others_are_counted(sends):
    conv_id = begun(timedelta(hours=3))
    for minutes in range(12):
        other(f"n{minutes}", NOON - timedelta(minutes=30 + minutes))

    ask(conv_id)

    assert [f"  n{n}\n" in received(sends) for n in range(12)] == [True] * 10 + [False] * 2
    assert "\n  - et 2 de plus\n" in received(sends)


@pytest.mark.parametrize("minutes, told", [(59, False), (61, True)])
def test_conversations_are_listed_only_after_an_hour_s_pause(sends, minutes, told):
    conv_id = begun(timedelta(minutes=minutes))
    other("Ailleurs", NOON - timedelta(minutes=5))

    ask(conv_id)

    assert ("Ailleurs" in received(sends)) is told


@pytest.mark.parametrize(
    "level, writer, told",
    [
        (access.RESTRICTED, ALICE, ["Publique", "Privée"]),
        (access.SHARED, ALICE, ["Publique"]),
        (access.OPEN, ALICE, ["Publique"]),
        (access.OPEN, BOB, []),
    ],
    ids=["private-alone", "shared", "open", "someone-else"],
)
def test_a_private_title_is_told_only_where_its_owner_is_alone(sends, level, writer, told):
    conv_id = begun(timedelta(hours=3))
    store.update_conversation(conv_id, access=level)
    other("Publique")
    other("Privée", level=access.RESTRICTED)

    ask(conv_id, author=writer)

    assert [title for title in ("Publique", "Privée") if title in received(sends)] == told


@pytest.mark.parametrize("writer, told", [(ALICE, "Et ensuite ?"), (BOB, note(WRITER.format(BOB)))])
def test_a_conversation_born_on_slack_is_told_its_writer_but_no_title(sends, writer, told):
    conv_id = begun(timedelta(hours=3), slack_thread=("C0123456789", "1765000000.000100"))
    other("Ailleurs")
    other("Chez Bob", owner=BOB)

    ask(conv_id, author=writer)

    assert received(sends) == told


def test_a_session_older_than_the_engine_markers_is_told_what_changed(sends):
    conv_id = begun(timedelta(days=1))
    with get_db() as session:
        session.execute(
            text("update conversations set engine_state = null, session_id = 'old' where id = :id"), {"id": conv_id}
        )

    ask(conv_id, author=BOB)

    assert received(sends) == note(TODAY, WRITER.format(BOB))


def test_a_command_leaves_alone_and_the_next_message_tells_what_changed(sends):
    conv_id = begun()
    ask(conv_id, "/compact garde les chiffres", BOB)
    assert received(sends) == "/compact garde les chiffres"

    ask(conv_id, "/c/abcd1234 dit quoi ?", BOB)
    assert received(sends) == note(WRITER.format(BOB), request="/c/abcd1234 dit quoi ?")


@pytest.mark.parametrize("read", ["last_told_at", "question_authors", "list_titles_since"])
def test_a_database_error_lets_the_message_leave_without_the_note(sends, mocker, caplog, read):
    conv_id = begun(timedelta(days=1))
    mocker.patch.object(store, read, side_effect=OperationalError("select", {}, Exception("db down")))

    ask(conv_id, author=BOB)

    assert received(sends) == "Et ensuite ?"
    assert "Changements depuis le dernier tour illisibles" in caplog.text
    assert store.get_conversation(conv_id).messages[-1].content == "Réponse factice : Et ensuite ?"
