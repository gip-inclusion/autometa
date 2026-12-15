"""Config env-var wiring tests."""

import importlib

import pytest

from web import config


@pytest.mark.parametrize(
    ("app", "expected"),
    [("autometa-staging-pr214", "autometa-staging-pr214"), (None, "staging")],
    ids=["scalingo", "fallback"],
)
def test_app_name_reads_scalingo_app_or_falls_back_to_the_environment(monkeypatch, app, expected):
    """Un mauvais nom de variable afficherait `[staging]` au lieu de l'app : exactement ce que le préfixe Slack corrige."""
    monkeypatch.setenv("AUTOMETA_ENV", "staging")
    if app is None:
        monkeypatch.delenv("APP", raising=False)
    else:
        monkeypatch.setenv("APP", app)
    import web.config as c

    importlib.reload(c)
    assert c.APP_NAME == expected
    importlib.reload(c)


def test_an_admin_written_with_capitals_is_read_in_lowercase_like_every_identity(monkeypatch):
    monkeypatch.setenv("ADMIN_USERS", " Alice.Martin@Example.org ,bob@example.org,")

    importlib.reload(config)
    admins = config.ADMIN_USERS
    monkeypatch.undo()
    importlib.reload(config)

    assert admins[:2] == ["alice.martin@example.org", "bob@example.org"]


def test_public_dashboards_buckets_read_deployment_env_var_names():
    # Why: the public buckets are provisioned under PUBLIC_DASHBOARDS_BUCKET_<ENV>
    # (conftest sets those names); a divergent key silently resolves to None and
    # blocks publication with public-bucket-not-configured.
    assert config.PUBLIC_S3_BUCKET_STAGING == "test-staging-bucket"
    assert config.PUBLIC_S3_BUCKET_PROD == "test-prod-bucket"


def test_ollama_defaults_stay_local_until_a_key_is_given(monkeypatch):
    # Why: un .env de dev peut surcharger ces variables ; on teste les valeurs par défaut livrées,
    # donc on retire la surcharge et on neutralise le chargement du .env pendant le rechargement.
    for var in ("OLLAMA_REMOTE_BASE_URL", "OLLAMA_MODEL", "OLLAMA_SMALL_MODEL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: None)
    import web.config as c

    importlib.reload(c)
    try:
        assert c.OLLAMA_REMOTE_BASE_URL == "https://ollama.com"
        assert c.OLLAMA_MODEL == "glm-5.2"
        assert c.OLLAMA_SMALL_MODEL == "gemma4:31b-cloud"
    finally:
        monkeypatch.undo()
        importlib.reload(c)


@pytest.mark.parametrize(
    "api_key, local_url, expected",
    [
        ("", None, "http://localhost:11434"),
        ("", "http://gpu:11434", "http://gpu:11434"),
        ("sk-abc", "http://gpu:11434", "https://ollama.com"),
    ],
)
def test_the_api_key_is_what_sends_conversations_off_premises(monkeypatch, api_key, local_url, expected):
    """Seule une clé explicite sort vers Ollama Cloud ; OLLAMA_BASE_URL reste l'instance locale d'avant."""
    monkeypatch.setenv("OLLAMA_API_KEY", api_key)
    if local_url:
        monkeypatch.setenv("OLLAMA_BASE_URL", local_url)
    reloaded = importlib.reload(config)
    try:
        assert reloaded.OLLAMA_BASE_URL == expected
    finally:
        monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
        importlib.reload(config)


@pytest.mark.parametrize(("value", "expected"), [("30", 30), ("0", 0), ("", 0)])
def test_emptying_the_relay_threshold_switches_it_off(monkeypatch, value, expected):
    monkeypatch.setenv("CONTEXT_RELAY_PCT", value)
    try:
        assert importlib.reload(config).CONTEXT_RELAY_PCT == expected
    finally:
        monkeypatch.undo()
        importlib.reload(config)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, False), ("true", True), ("TRUE", True), ("false", False), ("entity", False), ("", False)],
)
def test_work_objects_are_off_unless_asked(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("SLACK_WORK_OBJECTS", raising=False)
    else:
        monkeypatch.setenv("SLACK_WORK_OBJECTS", value)
    try:
        assert importlib.reload(config).SLACK_WORK_OBJECTS is expected
    finally:
        monkeypatch.undo()
        importlib.reload(config)
