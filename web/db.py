"""Database connection infrastructure (PostgreSQL + SQLAlchemy)."""

import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from . import config

logger = logging.getLogger(__name__)

engine = None
SessionLocal = None

SLOW_QUERY_THRESHOLD_MS = 100


def _attach_slow_query_listener(engine):
    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn, cursor, statement, parameters, context, executemany):
        context._autometa_query_start = time.perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def _after(conn, cursor, statement, parameters, context, executemany):
        start = getattr(context, "_autometa_query_start", None)
        if start is None:
            return
        duration_ms = (time.perf_counter() - start) * 1000
        if duration_ms < SLOW_QUERY_THRESHOLD_MS:
            return
        op = statement.lstrip().split(None, 1)[0].upper() if statement else ""
        rowcount = cursor.rowcount if cursor.rowcount is not None and cursor.rowcount >= 0 else None
        logger.info(
            "db.slow_query",
            extra={
                "db.operation": op,
                "db.duration": round(duration_ms, 2),
                "db.rowcount": rowcount,
            },
        )


def get_engine():
    global engine, SessionLocal
    if engine is None:
        engine = create_engine(
            config.DATABASE_URL,
            pool_size=config.DB_POOL_SIZE,
            max_overflow=config.DB_MAX_OVERFLOW,
            pool_pre_ping=True,
        )
        SessionLocal = sessionmaker(bind=engine)
        _attach_slow_query_listener(engine)
        logger.info(
            "SQLAlchemy engine created (pool_size=%s, max_overflow=%s)", config.DB_POOL_SIZE, config.DB_MAX_OVERFLOW
        )
    return engine


def get_session_factory():
    get_engine()
    return SessionLocal


test_session_var: ContextVar[Optional[Session]] = ContextVar("db_test_session", default=None)


@contextmanager
def get_db() -> Session:
    """Context manager yielding a SQLAlchemy Session. Auto-commits on success, rolls back on error."""
    test_session = test_session_var.get()
    if test_session is not None:
        # Why: SAVEPOINT to mirror prod commit/rollback semantics inside the shared test session.
        with test_session.begin_nested():
            yield test_session
        return

    factory = get_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def within(session: Optional[Session]) -> Session:
    """The given session, to take part in its transaction; a transaction of its own when there is none."""
    if session is not None:
        yield session
        return
    with get_db() as own:
        yield own


@contextmanager
def test_transaction():
    """Hold one session for a test; rolls back on exit so tests leave no durable DB state."""
    factory = get_session_factory()
    session = factory()
    token = test_session_var.set(session)
    try:
        yield
    finally:
        try:
            session.rollback()
        finally:
            test_session_var.reset(token)
            session.close()


def init_tables():
    """Create all tables from SQLAlchemy models (used in tests and initial setup)."""
    from .models import Base

    get_engine()
    Base.metadata.create_all(engine)
