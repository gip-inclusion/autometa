"""La connexion par Autometa (AUTH_MODE=app) contre un fournisseur OIDC local, et la porte fermée par défaut."""

import base64
import json
import re
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.routing import APIRoute
from itsdangerous import TimestampSigner
from starlette.requests import Request
from starlette.routing import Mount
from starlette.testclient import TestClient

from tests.conftest import IDP_ACCOUNTS, IDP_CLIENT_ID, IDP_PASSWORD, IDP_REDIRECT
from tests.identity import session_cookie, signed_in_as
from web import access, can, config, identity
from web.app import app
from web.routes import login

MEMBER, OUTSIDER, LOOKALIKE = IDP_ACCOUNTS
STATUS = "/api/auth/status"
LOGIN_ROUTES = {("GET", "/login"), ("GET", "/oauth2/callback"), ("POST", "/logout"), ("GET", "/logout")}
PUBLIC = LOGIN_ROUTES | {("OPTIONS", "/api/query")}


@pytest.fixture
def client():
    return TestClient(app, follow_redirects=False)


def to_provider(client, wanted=STATUS) -> str:
    """Le départ de la connexion : l'adresse du formulaire du fournisseur."""
    response = client.get("/login", params={"next": wanted})
    assert response.status_code == 302
    return response.headers["location"]


def back_from_provider(authorize_url: str, email: str) -> str:
    """La personne remplit le formulaire du fournisseur ; l'adresse de retour qu'il lui donne, code compris."""
    answer = httpx.post(authorize_url, data={"email": email, "password": IDP_PASSWORD}, timeout=5)
    assert answer.status_code == 302, answer.text
    back = urlsplit(answer.headers["location"])
    return f"{back.path}?{back.query}"


def sign_in(client, email, wanted=STATUS):
    return client.get(back_from_provider(to_provider(client, wanted), email))


def session_of(client) -> dict:
    """Ce que porte le cookie de session du client."""
    return json.loads(base64.b64decode(client.cookies["autometa_session"].split(".")[0]))


def request_with(headers: dict) -> Request:
    raw = [(name.lower().encode(), value.encode()) for name, value in headers.items()]
    return Request({"type": "http", "headers": raw, "session": {}})


def gated_routes() -> list[tuple[str, str]]:
    return sorted(
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in route.methods
        if (method, route.path) not in PUBLIC
    )


def test_every_route_names_one_rule_and_only_the_login_routes_and_the_cors_preflight_are_open_to_everyone():
    routes = [route for route in app.routes if isinstance(route, APIRoute)]
    mounts = [route for route in app.routes if isinstance(route, Mount)]

    assert {type(route) for route in app.routes} == {APIRoute, Mount}
    assert [route.path for route in routes if len(can.declared(route)) != 1] == []
    open_to_everyone = {
        (method, route.path)
        for route in routes
        for method in route.methods
        if access.RULES[can.declared(route)[0]] is access.everyone
    }
    assert open_to_everyone == PUBLIC
    assert all(isinstance(mount.app, identity.SessionOnly) for mount in mounts)


def test_every_line_of_the_table_is_named_by_a_route():
    named = {pair for route in app.routes if isinstance(route, APIRoute) for pair in can.declared(route)}

    assert set(access.RULES) - named == set()


def test_a_route_that_names_no_rule_answers_nobody(mocker, client):
    mocker.patch("web.can.declared", return_value=[])

    response = client.get(STATUS, headers=signed_in_as(MEMBER))

    assert response.status_code == 403


@pytest.mark.parametrize(("method", "path"), gated_routes())
def test_an_anonymous_request_never_gets_through_a_gated_route(app_mode, client, method, path):
    response = client.request(method, re.sub(r"\{[^}]+\}", "1", path))

    assert response.status_code == 401
    assert response.headers["HX-Refresh"] == "true"


@pytest.mark.parametrize("path", ["/static/favicon.svg", "/static/js/utils.js"])
def test_a_mount_is_closed_to_an_anonymous_request_and_open_to_a_session(app_mode, client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers=signed_in_as(MEMBER)).status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Forwarded-Email": MEMBER},
        {"X-Forwarded-User": "alice", "X-Forwarded-Email": MEMBER, "X-Auth-Request-Email": MEMBER},
    ],
)
def test_forged_identity_headers_are_ignored_in_app_mode(app_mode, client, headers):
    assert client.get(STATUS, headers=headers).status_code == 401
    assert identity.email(request_with(headers)) is None
    assert identity.log_user(request_with(headers)) is None


def test_a_page_asked_by_a_browser_is_sent_to_login_with_its_address(app_mode, client):
    response = client.get("/c/abc?x=1", headers={"Accept": "text/html,application/xhtml+xml"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2Fc%2Fabc%3Fx%3D1"


@pytest.mark.parametrize(
    "address",
    [
        "/connaissances/sites/mon%20site.md",
        "/connaissances/a%3Fb.md?x=1",
        "/connaissances/a%23b.md",
        "/connaissances/a%2Fb.md",
    ],
    ids=["espace", "point d'interrogation", "dièse", "barre oblique"],
)
def test_after_login_the_browser_comes_back_to_the_address_it_asked_as_it_wrote_it(app_mode, client, address):
    refused = client.get(address, headers={"Accept": "text/html"})
    wanted = parse_qs(urlsplit(refused.headers["location"]).query)["next"][0]

    assert sign_in(client, MEMBER, wanted=wanted).headers["location"] == address


@pytest.mark.parametrize("mode", ["proxy", "app"])
@pytest.mark.parametrize(
    ("origin", "allowed"), [("https://tableaux.example.org", True), ("https://ailleurs.example.org", False)]
)
def test_the_cors_preflight_of_the_query_route_is_answered_without_a_session(mocker, client, mode, origin, allowed):
    mocker.patch.object(config, "AUTH_MODE", mode)
    mocker.patch("web.routes.query.CORS_ALLOWED_ORIGINS", {"https://tableaux.example.org"})
    asked = {"Origin": origin, "Access-Control-Request-Method": "POST", "Sec-Fetch-Site": "cross-site"}

    response = client.options("/api/query", headers=asked)

    assert response.status_code == 204
    assert response.headers.get("Access-Control-Allow-Origin") == (origin if allowed else None)
    assert response.headers.get("Access-Control-Allow-Credentials") == ("true" if allowed else None)


def test_in_app_mode_the_query_itself_still_asks_for_a_session(app_mode, client):
    assert client.post("/api/query", json={"source": "matomo"}).status_code == 401


def test_login_goes_to_the_provider_with_state_nonce_and_pkce(app_mode, client):
    asked = parse_qs(urlsplit(to_provider(client)).query)

    assert asked["client_id"] == [IDP_CLIENT_ID]
    assert asked["redirect_uri"] == [IDP_REDIRECT]
    assert asked["scope"] == ["openid email profile"]
    assert asked["code_challenge_method"] == ["S256"]
    assert asked["state"][0]
    assert asked["nonce"][0]
    assert asked["code_challenge"][0]


def test_someone_of_the_domain_signs_in_and_is_noted_with_the_name_of_the_token(app_mode, client, seen):
    email, name = MEMBER, "Alice Martin"
    response = sign_in(client, email, wanted="/api/auth/status?after=login")

    assert response.status_code == 303
    assert response.headers["location"] == "/api/auth/status?after=login"
    seen.assert_called_once_with(email, name)
    assert client.get(STATUS).status_code == 200
    user = session_of(client)["user"]
    assert (user["email"], user["name"]) == (email, name)
    assert 0 < user["expires"] - time.time() <= 24 * 3600
    assert set(session_of(client)) == {"user"}


@pytest.mark.parametrize("email", [OUTSIDER, LOOKALIKE])
def test_whoever_the_provider_signs_in_with_a_verified_address_gets_a_session_whatever_the_domain(
    app_mode, client, seen, email
):
    response = sign_in(client, email)

    assert response.status_code == 303
    assert client.get(STATUS).status_code == 200
    assert session_of(client)["user"]["email"] == email
    seen.assert_called_once()


def test_the_session_cookie_is_kept_from_scripts_and_from_other_sites(app_mode, client):
    cookie = sign_in(client, MEMBER).headers["set-cookie"].lower()

    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "max-age=86400" in cookie


@pytest.mark.parametrize(
    ("email", "claims"),
    [
        pytest.param(MEMBER, {"email_verified": False}, id="adresse non vérifiée"),
        pytest.param(MEMBER, {"email_verified": "false"}, id="adresse non vérifiée, dite en texte"),
        pytest.param(MEMBER, {"email": None}, id="jeton sans adresse"),
        pytest.param(MEMBER, {"email": "inclusion.gouv.fr"}, id="adresse sans arobase"),
        pytest.param(MEMBER, {"email": "eve@example.org@inclusion.gouv.fr"}, id="adresse à deux arobases"),
        pytest.param(MEMBER, {"email": "@inclusion.gouv.fr"}, id="adresse sans partie locale"),
        pytest.param(MEMBER, {"email": "alice@"}, id="adresse sans domaine"),
    ],
)
def test_an_unverified_or_malformed_address_is_refused_and_gets_no_session(app_mode, client, seen, email, claims):
    app_mode.state.faults = {"claims": claims}

    response = sign_in(client, email)

    assert response.status_code == 403
    assert "Accès refusé" in response.text
    assert "autometa_session" not in client.cookies
    assert client.get(STATUS).status_code == 401
    seen.assert_not_called()


def test_a_refused_login_closes_the_session_that_was_open_in_this_browser(app_mode, client):
    sign_in(client, MEMBER)
    assert client.get(STATUS).status_code == 200

    app_mode.state.faults = {"claims": {"email_verified": False}}
    assert sign_in(client, OUTSIDER).status_code == 403

    assert client.get(STATUS).status_code == 401
    assert "autometa_session" not in client.cookies


@pytest.mark.parametrize(
    ("faults", "status"),
    [
        pytest.param({"claims": {"iss": "https://ailleurs.example.org"}}, 400, id="iss d'un autre fournisseur"),
        pytest.param({"claims": {"iss": None}}, 400, id="iss absent"),
        pytest.param({"claims": {"aud": "une-autre-application"}}, 400, id="aud d'une autre application"),
        pytest.param({"claims": {"nonce": "rejoué"}}, 400, id="nonce d'une autre connexion"),
        pytest.param({"claims": {"exp": 1_000_000_000}}, 400, id="jeton expiré"),
        pytest.param({"stranger_key": True}, 400, id="signé par une autre clé"),
        pytest.param({"no_id_token": True}, 403, id="aucun jeton d'identité"),
    ],
)
def test_an_identity_token_that_does_not_check_out_is_refused(app_mode, client, seen, faults, status):
    app_mode.state.faults = faults

    response = sign_in(client, MEMBER)

    assert response.status_code == status
    assert "autometa_session" not in client.cookies
    assert client.get(STATUS).status_code == 401
    seen.assert_not_called()


def test_a_return_whose_state_is_not_the_one_of_this_browser_is_refused(app_mode, client):
    back = back_from_provider(to_provider(client), MEMBER)
    stranger = TestClient(app, follow_redirects=False)

    assert stranger.get(back).status_code == 400
    assert client.get(back.replace("state=", "state=x")).status_code == 400
    assert client.get(STATUS).status_code == 401


def test_a_return_address_cannot_be_used_twice(app_mode, client):
    back = back_from_provider(to_provider(client), MEMBER)

    assert client.get(back).status_code == 303
    client.cookies.clear()
    assert client.get(back).status_code == 400


@pytest.mark.parametrize(
    "wanted", ["https://ailleurs.example.org/", "//ailleurs.example.org", "/\\ailleurs.example.org", "/\t/ailleurs", ""]
)
def test_after_login_only_an_address_of_this_site_is_followed(app_mode, client, wanted):
    assert sign_in(client, MEMBER, wanted=wanted).headers["location"] == "/"


@pytest.mark.parametrize(("length", "followed"), [(1024, True), (1025, False), (5000, False)])
def test_an_address_too_long_for_the_session_cookie_is_dropped_for_the_home_page(app_mode, client, length, followed):
    wanted = "/rechercher?q=".ljust(length, "x")

    assert len(client.get("/login", params={"next": wanted}).headers["set-cookie"]) < 4096
    assert sign_in(client, MEMBER, wanted=wanted).headers["location"] == (wanted if followed else "/")


def tampered(cookie: dict) -> dict:
    name, _, value = cookie["Cookie"].partition("=")
    payload, _, signature = value.partition(".")
    session = json.loads(base64.b64decode(payload))
    session["user"]["email"] = "admin@inclusion.gouv.fr"
    return {"Cookie": f"{name}={base64.b64encode(json.dumps(session).encode()).decode()}.{signature}"}


def signed_long_ago(mocker) -> dict:
    past = mocker.patch.object(TimestampSigner, "get_timestamp", return_value=int(time.time()) - 8 * 24 * 3600)
    cookie = signed_in_as(MEMBER)
    mocker.stop(past)
    return cookie


@pytest.mark.parametrize(
    "cookie",
    [
        pytest.param(lambda mocker: tampered(signed_in_as(MEMBER)), id="contenu modifié"),
        pytest.param(
            lambda mocker: session_cookie({"user": {"email": MEMBER, "expires": 9e12}}, secret="un-autre-secret" * 3),
            id="signé par un autre secret",
        ),
        pytest.param(
            lambda mocker: session_cookie({"user": {"email": MEMBER, "name": None, "expires": time.time() - 1}}),
            id="session expirée",
        ),
        pytest.param(signed_long_ago, id="cookie signé il y a plus d'un jour"),
        pytest.param(lambda mocker: {"Cookie": "autometa_session=n-importe-quoi"}, id="illisible"),
    ],
)
def test_a_cookie_that_is_tampered_or_expired_is_anonymous(mocker, app_mode, client, cookie):
    assert client.get(STATUS, headers=signed_in_as(MEMBER)).status_code == 200
    assert client.get(STATUS, headers=cookie(mocker)).status_code == 401


def test_logout_closes_the_session_and_shows_a_way_back(app_mode, client):
    sign_in(client, MEMBER)

    response = client.post("/logout")

    assert (response.status_code, response.headers["location"]) == (303, "/logout")
    assert client.get(STATUS).status_code == 401
    page = client.get("/logout")
    assert page.status_code == 200
    assert "Vous êtes déconnecté" in page.text
    assert 'href="/login"' in page.text


def test_a_provider_that_does_not_answer_gives_a_page_not_a_crash(app_mode, mocker, client):
    mocker.patch.object(config, "OIDC_ISSUER_URL", "http://127.0.0.1:9")
    login.provider.cache_clear()

    response = client.get("/login")

    assert response.status_code == 502
    assert "Connexion indisponible" in response.text


@pytest.mark.parametrize(("method", "path"), sorted(LOGIN_ROUTES))
def test_behind_the_proxy_the_login_routes_do_not_exist(client, method, path):
    assert client.request(method, path).status_code == 404


def test_behind_the_proxy_identity_is_the_forwarded_header_and_no_cookie_is_set(mocker, client):
    mocker.patch.object(config, "DEFAULT_USER", "admin@localhost")

    response = client.get(STATUS, headers={"X-Forwarded-Email": "Alice@Example.com"})

    assert response.status_code == 200
    assert "set-cookie" not in response.headers
    assert identity.email(request_with({"X-Forwarded-Email": "Alice@Example.com"})) == "alice@example.com"
    assert identity.email(request_with({})) == "admin@localhost"
    assert identity.log_user(request_with({"X-Forwarded-User": "alice"})) == "alice"


def test_behind_the_proxy_a_session_cookie_gives_no_identity(mocker, client, seen):
    mocker.patch.object(config, "AUTH_MODE", "app")
    cookie = signed_in_as(MEMBER)
    mocker.patch.object(config, "AUTH_MODE", "proxy")
    mocker.patch.object(config, "DEFAULT_USER", "admin@localhost")
    request = Request({"type": "http", "headers": [], "session": {"user": {"email": MEMBER, "expires": 9e12}}})

    assert identity.email(request) == "admin@localhost"
    assert client.get("/openapi.json", headers=cookie).status_code == 200
    seen.assert_called_once_with("admin@localhost")
