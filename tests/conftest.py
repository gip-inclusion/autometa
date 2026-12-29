"""Pytest configuration — uses a separate _test database to never touch dev/prod data."""

import importlib
import os
import socket
from functools import partialmethod
from pathlib import Path
from urllib.parse import urlparse, urlunparse

from dotenv import load_dotenv

# Avant toute lecture de DATABASE_URL, sinon un poste sans variable exportée se connecte au socket
# local au lieu de la base de docker-compose. Les variables déjà exportées (CI) l'emportent.
# Why: le chemin est ancré au dépôt — sans argument, python-dotenv remonte l'arborescence et finit
# par prendre le .env du répertoire personnel, qui pointe sur une tout autre base.
load_dotenv(Path(__file__).parent.parent / ".env")

# Force a dedicated test database BEFORE any app code loads config.
# If DATABASE_URL already ends with _test (CI), keep it. Otherwise append _test.
_original_url = os.environ.get("DATABASE_URL", "")
if _original_url and not urlparse(_original_url).path.endswith("_test"):
    parsed = urlparse(_original_url)
    os.environ["DATABASE_URL"] = urlunparse(parsed._replace(path=parsed.path + "_test"))

# Why: un test qui oublie de mocker notify_alert_channel posterait dans le vrai canal d'alerte.
# Neutralise pour toute invocation de pytest (CI, IDE, ad-hoc), pas seulement les cibles Makefile.
os.environ["SLACK_BOT_TOKEN"] = ""
os.environ["SLACK_ALERT_CHANNEL"] = ""
# Why: un test qui déroule le démarrage de l'application ouvrirait une vraie connexion Slack.
os.environ["SLACK_CHAT_LISTEN"] = "false"
os.environ["SLACK_CHART_IMAGES"] = "false"
os.environ["SLACK_WORK_OBJECTS"] = ""

os.environ.setdefault("AUTOMETA_SSE_MESSAGE_WAIT_TIMEOUT", "0.05")
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("PUBLIC_DASHBOARDS_BUCKET_STAGING", "test-staging-bucket")
os.environ.setdefault("PUBLIC_DASHBOARDS_BUCKET_PROD", "test-prod-bucket")

import pytest
from starlette.testclient import TestClient

# Why: la garde d'origine refuse une écriture qui ne vient pas d'une page de l'application ; tout client de
# test parle comme une telle page, et un test de contrefaçon écrit ses propres en-têtes.
TestClient.__init__ = partialmethod(TestClient.__init__, headers={"Sec-Fetch-Site": "same-origin"})


# Create the test database if it doesn't exist (uses the original URL to connect)
def _ensure_test_db():
    import psycopg2
    from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

    test_url = os.environ["DATABASE_URL"]
    db_name = urlparse(test_url).path.lstrip("/")

    conn = psycopg2.connect(_original_url)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,))
    if not cur.fetchone():
        cur.execute(f'CREATE DATABASE "{db_name}"')
    conn.close()


@pytest.fixture(scope="session")
def _db():
    _ensure_test_db()

    from web.schema import init_db

    init_db()


@pytest.fixture(autouse=True)
def _s3_default_404(mocker):
    """Default S3 head_object/get_object to NoSuchKey for CI (no real S3 endpoint); tests override as needed."""
    from botocore.exceptions import ClientError

    from web import s3

    nf = ClientError({"Error": {"Code": "NoSuchKey", "Message": "x"}}, "Op")
    mocker.patch.object(s3._client, "head_object", side_effect=nf)
    mocker.patch.object(s3._client, "get_object", side_effect=nf)


@pytest.fixture(autouse=True)
def rendered_blocks():
    """Chaque test rend ses propres blocs : le cache des blocs terminés vit autant que le processus."""
    from web import conversation_html

    conversation_html.block_cache.clear()


@pytest.fixture(autouse=True)
def seen(request, mocker):
    """Hors intégration, le passage d'une personne n'est pas écrit : la table users demande une base."""
    if not (request.node.get_closest_marker("integration") or request.node.get_closest_marker("e2e")):
        return mocker.patch("web.users.seen")


@pytest.fixture(autouse=True)
def _reset_otel_provider():
    # Why: trace.set_tracer_provider() is a Once-guarded global; once any test installs a
    # provider, subsequent set_tracer_provider() calls silently no-op. Reset the guard before
    # each test so per-test InMemorySpanExporter setups actually take effect.
    from opentelemetry import trace
    from opentelemetry.util._once import Once

    trace._TRACER_PROVIDER = None
    trace._TRACER_PROVIDER_SET_ONCE = Once()
    yield


MATOMO_TEST_SITE_ID = int(os.environ.get("MATOMO_TEST_SITE_ID", "117"))
MATOMO_TEST_PERIOD = os.environ.get("MATOMO_TEST_PERIOD", "month")
MATOMO_TEST_DATE = os.environ.get("MATOMO_TEST_DATE", "2025-12-01")
MATOMO_TEST_DIMENSION_ID = int(os.environ.get("MATOMO_TEST_DIMENSION_ID", "1"))
MATOMO_TEST_SEGMENT = os.environ.get("MATOMO_TEST_SEGMENT", "pageUrl=@/gps/")


def truncate_all_tables():
    from sqlalchemy import text

    from web.db import get_db

    with get_db() as session:
        session.execute(
            text("""
            TRUNCATE TABLE conversation_message_embeddings, messages, conversation_tags, report_tags,
                uploaded_files, cron_runs, agents, agent_proposals, cron_batch_runs, dashboards, dashboard_tags, dashboard_publications, pinned_items,
                user_favorites, users, memories,
                reports, conversations, tags,
                matomo_baselines, matomo_dimensions, matomo_segments,
                matomo_events, metabase_cards, metabase_dashboards,
                source_inventory_items, source_inventory_runs,
                audit_runs, audit_issues, audit_criteria, audit_sends
                CASCADE;
        """)
        )


@pytest.fixture
def app(_db):
    import web.redis_conn
    from web import database

    web.redis_conn._pool = None

    importlib.reload(database)

    from web.app import app as fastapi_app

    yield fastapi_app

    truncate_all_tables()
    web.redis_conn._pool = None


@pytest.fixture
def client(app):
    return TestClient(app)


IDP_CLIENT_ID, IDP_CLIENT_SECRET = "autometa-test", "test-client-secret"
IDP_REDIRECT = "http://testserver/oauth2/callback"
IDP_PASSWORD = "mot-de-passe-de-test"
# Dans l'ordre : du domaine, d'un autre domaine, d'un domaine qui ressemble ; le fournisseur les connecte tous.
IDP_ACCOUNTS = {
    "alice@inclusion.gouv.fr": (IDP_PASSWORD, "Alice Martin"),
    "mallory@example.org": (IDP_PASSWORD, "Mallory"),
    "eve@inclusion.gouv.fr.example.org": (IDP_PASSWORD, "Eve"),
}


@pytest.fixture(scope="session")
def idp():
    """Le fournisseur local, servi en HTTP réel sur un port libre le temps de la session de tests."""
    import threading
    import time

    import uvicorn

    from tests.oidc_provider import provider_app

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    issuer = f"http://127.0.0.1:{port}"
    provider = provider_app(issuer, IDP_CLIENT_ID, IDP_CLIENT_SECRET, IDP_REDIRECT, IDP_ACCOUNTS)
    # Why: sans borne, l'arrêt attend la fermeture de la dernière connexion gardée ouverte, et la fin des tests avec lui.
    settings = uvicorn.Config(provider, host="127.0.0.1", port=port, log_level="warning", timeout_graceful_shutdown=1)
    server = uvicorn.Server(settings)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    yield provider, issuer
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def app_mode(mocker, idp):
    from web import config
    from web.routes import login

    provider, issuer = idp
    provider.state.faults = {}
    mocker.patch.object(config, "AUTH_MODE", "app")
    mocker.patch.object(config, "OIDC_ISSUER_URL", issuer)
    mocker.patch.object(config, "OIDC_CLIENT_ID", IDP_CLIENT_ID)
    mocker.patch.object(config, "OIDC_CLIENT_SECRET", IDP_CLIENT_SECRET)
    mocker.patch.object(config, "OIDC_REDIRECT_URL", IDP_REDIRECT)
    login.provider.cache_clear()
    yield provider
    login.provider.cache_clear()


@pytest.fixture
def silent_redis(mocker):
    """Redis qui accepte la connexion sans jamais répondre."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        mocker.patch("web.config.REDIS_URL", f"redis://127.0.0.1:{server.getsockname()[1]}/0")
        mocker.patch("web.redis_conn.SOCKET_TIMEOUT", 0.2)
        mocker.patch("web.redis_conn._pool", None)
        yield
