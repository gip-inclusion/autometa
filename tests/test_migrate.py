"""Tests for the deploy migration runner."""

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.exc import OperationalError

from lib import migrate


def unreachable_then_ready(mocker, failures):
    """Moteur qui refuse `failures` connexions avant d'accepter, comme un addon qui démarre."""
    outcomes = [OperationalError("SELECT 1", {}, Exception("connection refused"))] * failures + [mocker.MagicMock()]
    engine = mocker.MagicMock()
    engine.connect.side_effect = outcomes
    mocker.patch("lib.migrate.get_engine", return_value=engine)
    mocker.patch("lib.migrate.time.sleep")
    return engine


def test_wait_for_database_retries_until_the_addon_accepts_connections(mocker):
    engine = unreachable_then_ready(mocker, failures=3)

    assert migrate.wait_for_database() is True
    assert engine.connect.call_count == 4


def test_wait_for_database_gives_up_at_the_deadline(mocker):
    mocker.patch("lib.migrate.get_engine").return_value.connect.side_effect = OperationalError(
        "SELECT 1", {}, Exception("connection refused")
    )
    mocker.patch("lib.migrate.time.sleep")

    assert migrate.wait_for_database(timeout=0) is False


def test_main_aborts_without_running_alembic_when_the_database_never_comes_up(mocker):
    mocker.patch("lib.migrate.wait_for_database", return_value=False)
    run = mocker.patch("lib.migrate.subprocess.run")
    notify = mocker.patch("lib.migrate.notify_alert_channel")

    assert migrate.main() == 1
    run.assert_not_called()
    notify.assert_called_once()


def test_main_alerts_and_returns_the_exit_code_when_alembic_fails(mocker):
    mocker.patch("lib.migrate.wait_for_database", return_value=True)
    mocker.patch("lib.migrate.subprocess.run").return_value.returncode = 1
    notify = mocker.patch("lib.migrate.notify_alert_channel")

    assert migrate.main() == 1
    notify.assert_called_once()


def test_main_runs_upgrade_head(mocker):
    mocker.patch("lib.migrate.wait_for_database", return_value=True)
    run = mocker.patch("lib.migrate.subprocess.run")
    run.return_value.returncode = 0
    notify = mocker.patch("lib.migrate.notify_alert_channel")

    assert migrate.main() == 0
    assert [c.args[0] for c in run.call_args_list] == [["alembic", "upgrade", "head"]]
    notify.assert_not_called()


def test_the_migrations_form_one_chain_with_a_single_head():
    assert len(ScriptDirectory.from_config(Config("alembic.ini")).get_heads()) == 1
