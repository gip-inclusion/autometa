"""Tests for web/db.py — SQLAlchemy slow-query listener."""

import logging

import pytest
from sqlalchemy import text

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]


def test_slow_query_listener_logs_above_threshold(mocker, caplog):
    from web.db import get_engine

    engine = get_engine()
    mocker.patch("web.db.SLOW_QUERY_THRESHOLD_MS", 0)

    with caplog.at_level(logging.INFO, logger="web.db"):
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))

    matches = [r for r in caplog.records if r.message == "db.slow_query"]
    assert len(matches) >= 1
    record = matches[0]
    assert getattr(record, "db.operation") == "SELECT"
    assert getattr(record, "db.duration") >= 0


def test_slow_query_listener_skips_below_threshold(mocker, caplog):
    from web.db import get_engine

    engine = get_engine()
    mocker.patch("web.db.SLOW_QUERY_THRESHOLD_MS", 10_000)

    with caplog.at_level(logging.INFO, logger="web.db"):
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))

    assert not any(r.message == "db.slow_query" for r in caplog.records)


def test_the_pool_takes_its_size_from_the_configuration(mocker):
    import web.db

    mocker.patch.object(web.db, "engine", None)
    mocker.patch.object(web.db, "SessionLocal", None)
    mocker.patch.object(web.db.config, "DB_POOL_SIZE", 7)
    mocker.patch.object(web.db.config, "DB_MAX_OVERFLOW", 11)

    engine = web.db.get_engine()

    assert (engine.pool.size(), engine.pool._max_overflow) == (7, 11)
    engine.dispose()
