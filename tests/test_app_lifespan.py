"""Tests for web/app.py lifespan — dashboard_storage schema bootstrap at startup."""

import asyncio
from threading import Event

import pytest
from huggingface_hub.errors import HFValidationError
from sqlalchemy.exc import SQLAlchemyError

from web import app as app_module


def _mock_lifespan_deps(mocker):
    mocker.patch("web.app.warmup")
    mocker.patch("web.app.prepare_embedding_model")
    mocker.patch("web.app.prefetch_masking_model")
    mocker.patch("web.app.sync_to_s3.start_sync_watcher")
    mocker.patch("web.app.runner.startup", new=mocker.AsyncMock())
    mocker.patch("web.app.runner.shutdown", new=mocker.AsyncMock())
    mocker.patch("web.app.close_redis", new=mocker.AsyncMock())
    mocker.patch("web.app.config.MEMORY_PROFILE_INTERVAL", 0)


async def _drive_lifespan():
    async with app_module.lifespan(app_module.app):
        pass


def test_lifespan_bootstraps_dashboard_storage_schema(mocker):
    _mock_lifespan_deps(mocker)
    ensure = mocker.patch("web.app.failure_detection.ensure_schema")

    asyncio.run(_drive_lifespan())

    ensure.assert_called_once()


def test_lifespan_survives_schema_bootstrap_failure(mocker, caplog):
    _mock_lifespan_deps(mocker)
    mocker.patch("web.app.failure_detection.ensure_schema", side_effect=SQLAlchemyError("db down"))

    asyncio.run(_drive_lifespan())

    assert "dashboard_storage" in caplog.text


def test_lifespan_opens_the_slack_listener_and_closes_it_on_shutdown(mocker):
    _mock_lifespan_deps(mocker)
    mocker.patch("web.app.failure_detection.ensure_schema")
    start = mocker.patch("web.app.slack_listener.start")

    asyncio.run(_drive_lifespan())

    start.return_value.close.assert_called_once()


def test_lifespan_closes_slack_after_the_runner_and_still_closes_redis_when_that_fails(mocker):
    _mock_lifespan_deps(mocker)
    mocker.patch("web.app.failure_detection.ensure_schema")
    start = mocker.patch("web.app.slack_listener.start")
    order = []
    app_module.runner.shutdown.side_effect = lambda: order.append("runner")

    def failing_close():
        order.append("slack")
        raise RuntimeError("close failed")

    start.return_value.close.side_effect = failing_close
    app_module.close_redis.side_effect = lambda: order.append("redis")

    with pytest.raises(RuntimeError, match="close failed"):
        asyncio.run(_drive_lifespan())

    assert order == ["runner", "slack", "redis"]


def test_lifespan_runs_without_a_slack_listener(mocker):
    _mock_lifespan_deps(mocker)
    mocker.patch("web.app.failure_detection.ensure_schema")
    mocker.patch("web.app.slack_listener.start", return_value=None)

    asyncio.run(_drive_lifespan())

    app_module.runner.shutdown.assert_awaited_once()


def test_lifespan_starts_serving_while_embedding_preparation_is_pending(mocker):
    _mock_lifespan_deps(mocker)
    mocker.patch("web.app.failure_detection.ensure_schema")
    started = Event()
    finished = Event()

    def prepare(stop_event):
        started.set()
        assert stop_event.wait(5)
        finished.set()

    load = mocker.patch("web.app.prepare_embedding_model", side_effect=prepare)

    async def run():
        async with app_module.lifespan(app_module.app):
            assert await asyncio.to_thread(started.wait, 2)
            assert not finished.is_set()
        assert finished.is_set()

    asyncio.run(run())

    load.assert_called_once()


def test_shutdown_stops_the_download_of_the_masking_model(mocker):
    _mock_lifespan_deps(mocker)
    mocker.patch("web.app.failure_detection.ensure_schema")
    finished = Event()
    mocker.patch("web.app.prefetch_masking_model", side_effect=lambda stop: stop.wait(5) and finished.set())

    asyncio.run(_drive_lifespan())

    assert finished.is_set()


@pytest.mark.parametrize("error", [HFValidationError("invalid model"), ValueError("corrupted cache")])
def test_lifespan_logs_embedding_failure_once_and_keeps_serving(mocker, caplog, error):
    _mock_lifespan_deps(mocker)
    mocker.patch("web.app.failure_detection.ensure_schema")
    slack = mocker.patch("web.app.slack_listener.start").return_value
    prepare = mocker.patch("web.app.prepare_embedding_model", side_effect=error)

    asyncio.run(_drive_lifespan())

    records = [r for r in caplog.records if r.name == app_module.__name__ and r.levelname == "ERROR"]
    assert len(records) == 1
    assert records[0].message == "Embedding model preparation failed unexpectedly"
    assert records[0].exc_info[1] is error
    prepare.assert_called_once()
    app_module.runner.shutdown.assert_awaited_once()
    slack.close.assert_called_once()
    app_module.close_redis.assert_awaited_once()


def test_embedding_preparation_callback_ignores_cancellation(caplog):
    async def run():
        task = asyncio.create_task(asyncio.sleep(60))
        task.add_done_callback(app_module.report_embedding_preparation)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()

    asyncio.run(run())

    assert not [record for record in caplog.records if record.name == app_module.__name__]
