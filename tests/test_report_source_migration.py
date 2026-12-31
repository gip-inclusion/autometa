"""The migration that ties each report to the conversation that saved it, played by its `upgrade()`."""

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations

from web.database import store
from web.db import get_db
from web.models import Conversation, Message, Report

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("client")]

MIGRATION = Path(__file__).parent.parent / "alembic/versions/5b0e7d92c4a8_reports_source_conversation.py"


def migrate(step: str) -> None:
    spec = importlib.util.spec_from_file_location("report_source_migration", MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with get_db() as session, Operations.context(MigrationContext.configure(session.connection())):
        getattr(migration, step)()


def say_saved(report, *, after=timedelta(seconds=2), text=None, copy_of=None, copied_at=None, kind="tool_result"):
    """A conversation whose message says the report was saved; a copy is made after the message it repeats."""
    conversation = store.create_conversation(user_id="alice@example.org")
    said_at = report.created_at + after
    with get_db() as session:
        stored = session.get(Conversation, conversation.id)
        stored.forked_from = copy_of
        stored.created_at = copied_at or report.created_at - timedelta(minutes=5)
        content = text or f'{{"tool": "Bash", "output": "Created report {report.id}"}}'
        session.add(Message(conversation_id=conversation.id, type=kind, role=kind, content=content, timestamp=said_at))
    return conversation.id


def source_of(report) -> str | None:
    with get_db() as session:
        return session.get(Report, report.id).source_conversation_id


def test_a_report_is_tied_to_the_conversation_that_saved_it_once_and_for_all():
    report = store.create_report(title="Trafic", content="x")
    saved_in = say_saved(report)

    migrate("upgrade")
    migrate("upgrade")
    assert source_of(report) == saved_in

    migrate("downgrade")
    assert source_of(report) == saved_in


def test_an_existing_link_is_kept():
    report = store.create_report(title="Trafic", content="x", source_conversation_id="deja-liee")
    say_saved(report)

    migrate("upgrade")

    assert source_of(report) == "deja-liee"


def test_the_original_wins_over_its_copies_and_a_copy_can_save_its_own_report():
    report = store.create_report(title="Trafic", content="x")
    later = report.created_at + timedelta(days=1)
    say_saved(report, copy_of="origine", copied_at=later)
    original = say_saved(report)
    say_saved(report, copy_of="origine", copied_at=later)
    own = store.create_report(title="Suite", content="x")
    copy = say_saved(own, copy_of=original)

    migrate("upgrade")

    assert (source_of(report), source_of(own)) == (original, copy)


def test_the_closest_message_wins_when_two_conversations_name_the_report():
    report = store.create_report(title="Trafic", content="x")
    say_saved(report, after=timedelta(minutes=9))
    saved_in = say_saved(report)

    migrate("upgrade")

    assert source_of(report) == saved_in


@pytest.mark.parametrize(
    "said",
    [
        {"after": timedelta(minutes=11)},
        {"kind": "assistant"},
        {"copy_of": "origine", "copied_at": datetime(2100, 1, 1, tzinfo=UTC)},
        {"text": "Updated report 1 to version 2"},
        {"text": "Created report 99999999999999999999"},
    ],
    ids=["too late", "not an output", "a copy", "an update", "a number out of range"],
)
def test_a_message_that_does_not_prove_the_save_ties_nothing(said):
    report = store.create_report(title="Trafic", content="x")
    say_saved(report, **said)

    migrate("upgrade")

    assert source_of(report) is None


def test_two_reports_saved_by_one_command_are_both_tied():
    first, second = (store.create_report(title=title, content="x") for title in ("Un", "Deux"))
    saved_in = say_saved(first, text=f"Created report {first.id}\nCreated report {second.id}")

    migrate("upgrade")

    assert [source_of(first), source_of(second)] == [saved_in, saved_in]
