"""Les réglages d'authentification lus au démarrage : mode, secrets exigés, admin par défaut."""

import subprocess
import sys

import pytest

APP_SETTINGS = {
    "AUTH_MODE": "app",
    "OAUTH2_PROXY_OIDC_ISSUER_URL": "https://idp.example.org/application/o/autometa/",
    "OAUTH2_PROXY_CLIENT_ID": "autometa",
    "OAUTH2_PROXY_CLIENT_SECRET": "client-secret",
    "OAUTH2_PROXY_REDIRECT_URL": "https://autometa.example.org/oauth2/callback",
    "SESSION_SECRET": "s" * 32,
}


def read_config(expression: str, setup: str = "from web import config", **env: str) -> subprocess.CompletedProcess:
    """Importe web.config dans un processus neuf, avec ce seul environnement."""
    return subprocess.run(
        [sys.executable, "-c", f"{setup}; print(({expression}))"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "DEFAULT_USER": "admin@localhost", "ADMIN_USERS": "a@example.org", **env},
        check=False,
    )


def test_the_proxy_is_the_mode_when_nothing_is_set():
    assert read_config("config.AUTH_MODE,").stdout == "('proxy',)\n"


def test_app_mode_starts_with_its_settings_and_reuses_those_of_the_proxy():
    result = read_config("config.AUTH_MODE, config.OIDC_CLIENT_ID, config.OIDC_REDIRECT_URL", **APP_SETTINGS)

    assert result.stdout == "('app', 'autometa', 'https://autometa.example.org/oauth2/callback')\n"


@pytest.mark.parametrize(
    "env",
    [
        pytest.param({"AUTH_MODE": "application"}, id="mode inconnu"),
        pytest.param(APP_SETTINGS | {"AUTH_MODE": "App"}, id="mode écrit autrement que le script ne le lit"),
        pytest.param({"AUTH_MODE": "app"}, id="mode app sans réglage"),
        pytest.param(APP_SETTINGS | {"SESSION_SECRET": ""}, id="sans secret de session"),
        pytest.param(APP_SETTINGS | {"SESSION_SECRET": "court"}, id="secret de session trop court"),
        pytest.param(APP_SETTINGS | {"OAUTH2_PROXY_REDIRECT_URL": ""}, id="sans adresse de retour"),
        pytest.param(APP_SETTINGS | {"OAUTH2_PROXY_CLIENT_SECRET": ""}, id="sans secret du client"),
    ],
)
def test_the_application_refuses_to_start_on_a_mode_it_cannot_serve(env):
    result = read_config("config.AUTH_MODE", **env)

    assert result.returncode != 0
    assert "AUTH_MODE" in result.stderr


@pytest.mark.parametrize(
    ("env", "domains"),
    [
        ({}, ["inclusion.gouv.fr"]),
        ({"OAUTH2_PROXY_EMAIL_DOMAINS": "Inclusion.gouv.fr, autre.example"}, ["autre.example", "inclusion.gouv.fr"]),
    ],
    ids=["par défaut", "domaines du proxy"],
)
def test_the_entry_rule_reads_the_domains_the_proxy_admits(env, domains):
    result = read_config("sorted(config.ALLOWED_EMAIL_DOMAINS)", **env)

    assert result.stdout == f"{domains}\n"


def test_an_address_outside_the_domains_stays_out_at_login_and_from_slack_even_listed_in_the_environment():
    outsider, member = "invitee@ailleurs.example", "alice@inclusion.gouv.fr"
    result = read_config(
        f"identity.allowed({member!r}), identity.allowed({outsider!r}), "
        f"identity.signed_in({{'user': {{'email': {outsider!r}, 'expires': 9e12}}}}), "
        f"slack_ask.admitted({{'email': {outsider!r}, 'member': True}})",
        setup="from web import identity, slack_ask; slack_ask.store.owns_conversations = lambda email: False",
        OAUTH2_ALLOWED_EMAILS=outsider,
    )

    assert result.stdout == "(True, False, None, False)\n"


@pytest.mark.parametrize("mode", [{}, APP_SETTINGS], ids=["mode proxy", "mode app"])
@pytest.mark.parametrize("domains", ["*", "inclusion.gouv.fr, .inclusion.gouv.fr", "*.inclusion.gouv.fr"])
def test_the_application_refuses_to_start_on_a_domain_the_proxy_reads_as_a_wildcard(mode, domains):
    result = read_config("config.ALLOWED_EMAIL_DOMAINS", **mode, OAUTH2_PROXY_EMAIL_DOMAINS=domains)

    assert result.returncode != 0
    assert "OAUTH2_PROXY_EMAIL_DOMAINS" in result.stderr
    assert "domaines exacts" in result.stderr


@pytest.mark.parametrize(
    ("env", "admin"),
    [
        ({"ADMIN_USERS": ""}, False),
        ({"AUTOMETA_ENV": "prod"}, False),
        ({"AUTOMETA_ENV": "staging"}, False),
        ({"AUTOMETA_ENV": "review"}, False),
        ({}, True),
    ],
    ids=["liste posée en local", "prod", "staging", "review app", "poste local sans liste"],
)
def test_the_default_identity_is_admin_only_on_a_local_machine_without_a_list(env, admin):
    unset = {} if "ADMIN_USERS" in env else {"ADMIN_USERS": None}
    environment = {"PATH": "/usr/bin:/bin", **env}
    result = subprocess.run(
        [sys.executable, "-c", "from web import config; print('admin@localhost' in config.ADMIN_USERS)"],
        capture_output=True,
        text=True,
        env={name: value for name, value in (environment | unset).items() if value is not None},
        check=False,
    )

    assert result.stdout == f"{admin}\n"


@pytest.mark.parametrize(
    ("env", "cookie", "secure"),
    [({"AUTOMETA_ENV": "prod"}, "__Host-autometa", True), ({}, "autometa_session", False)],
    ids=["sur un serveur", "sur un poste local"],
)
def test_on_a_server_the_session_cookie_is_bound_to_the_host_and_to_https(env, cookie, secure):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from web.app import app; kw = app.user_middleware[0].kwargs; "
            "print(kw['session_cookie'], kw['https_only'], kw['same_site'], kw['max_age'])",
        ],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "DATABASE_URL": "", **env},
        check=False,
    )

    assert result.stdout.splitlines()[-1] == f"{cookie} {secure} lax 86400"


QUERY_FROM = (
    "from starlette.testclient import TestClient; from web.app import app; client = TestClient(app, headers={{}}); "
    "asked = {{'Origin': {origin!r}, 'Sec-Fetch-Site': 'cross-site', 'Cookie': 'autometa_session=x'}}; "
    "print(client.post('/api/query', content='{{}}', headers=asked).json(), "
    "client.options('/api/query', headers=asked).headers.get('access-control-allow-origin'))"
)


@pytest.mark.parametrize(
    ("env", "origin", "admitted"),
    [
        pytest.param({"AUTOMETA_ENV": "prod"}, "http://localhost:5000", False, id="prod, localhost"),
        pytest.param({"AUTOMETA_ENV": "staging"}, "http://127.0.0.1:5000", False, id="staging, 127.0.0.1"),
        pytest.param({"AUTOMETA_ENV": "review"}, "http://localhost:5000", False, id="review app, localhost"),
        pytest.param({}, "http://localhost:5000", True, id="poste local, localhost"),
        pytest.param({}, "http://127.0.0.1:5000", True, id="poste local, 127.0.0.1"),
        pytest.param(
            {"AUTOMETA_ENV": "prod", "CORS_ALLOWED_ORIGINS": "http://localhost:5000"},
            "http://localhost:5000",
            True,
            id="prod, localhost donné par la variable",
        ),
        pytest.param(
            {"AUTOMETA_ENV": "prod"}, "https://autometa.inclusion.gouv.fr", True, id="prod, adresse de l'application"
        ),
    ],
)
def test_a_local_origin_writes_on_the_query_route_by_default_only_on_a_local_machine(env, origin, admitted):
    result = subprocess.run(
        [sys.executable, "-c", QUERY_FROM.format(origin=origin)],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "DEFAULT_USER": "admin@localhost", **env},
        check=False,
    )

    refused = "{'detail': \"requête venue d'une autre origine\"} None\n"
    assert result.stdout == (f"{{'error': 'JSON body required'}} {origin}\n" if admitted else refused), result.stderr
