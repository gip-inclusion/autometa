"""La garde d'origine : une écriture n'est admise que d'une page de l'application, dans les deux modes."""

import pytest
from starlette.testclient import TestClient

from tests.signed_in import signed_in_as
from web import config
from web.app import app

REPORT = "/api/csp-report"
REFUSAL = {"detail": "requête venue d'une autre origine"}
MEMBER = "alice@inclusion.gouv.fr"
ALLOWED_ORIGIN = "https://tableaux.example.org"

FORGED = [
    pytest.param({"Sec-Fetch-Site": "cross-site"}, id="autre site"),
    pytest.param({"Sec-Fetch-Site": "same-site"}, id="site frère du même domaine"),
    pytest.param({"Sec-Fetch-Site": "none"}, id="hors de toute page"),
    pytest.param({"Sec-Fetch-Site": "same-site", "Origin": "http://testserver"}, id="site frère, Origin maquillé"),
    pytest.param({"Origin": "https://ailleurs.example.org"}, id="Origin étranger sans Sec-Fetch-Site"),
    pytest.param({"Origin": "http://testserver.example.org"}, id="Origin qui ressemble"),
    pytest.param({"Origin": "null"}, id="Origin opaque"),
    pytest.param({"Cookie": "autometa_session=x"}, id="cookie sans Origin ni Sec-Fetch-Site"),
    pytest.param({"Authorization": "Basic YTpi"}, id="Authorization sans Origin ni Sec-Fetch-Site"),
]


@pytest.fixture
def client():
    """Un client sans l'en-tête que tests/conftest.py donne par défaut : chaque test écrit les siens."""
    return TestClient(app, headers={}, follow_redirects=False)


@pytest.mark.parametrize("headers", FORGED)
def test_a_write_from_elsewhere_is_refused_before_any_route(client, seen, headers):
    response = client.post(REPORT, content="{}", headers=headers)

    assert (response.status_code, response.json()) == (403, REFUSAL)
    seen.assert_not_called()


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("path", ["/api/conversations/1", "/static/favicon.svg", "/adresse/sans/route"])
def test_every_writing_method_is_refused_on_routes_mounts_and_unknown_paths(client, method, path):
    response = client.request(method, path, headers={"Sec-Fetch-Site": "cross-site"})

    assert (response.status_code, response.json()) == (403, REFUSAL)


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({"Sec-Fetch-Site": "same-origin"}, id="page de l'application"),
        pytest.param({"Origin": "http://testserver"}, id="Origin égal à Host, sans Sec-Fetch-Site"),
        pytest.param({"Origin": "http://testserver", "Cookie": "autometa_session=x"}, id="Origin égal à Host, cookie"),
        pytest.param({}, id="hors navigateur : ni Origin, ni cookie, ni Authorization"),
        pytest.param({"X-Forwarded-Email": MEMBER}, id="hors navigateur, identité posée par le proxy"),
    ],
)
def test_a_write_from_the_application_or_from_outside_a_browser_reaches_its_route(client, seen, headers):
    response = client.post(REPORT, content="illisible", headers=headers)

    assert response.status_code == 400
    seen.assert_called_once()


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
@pytest.mark.parametrize("headers", FORGED)
def test_a_request_that_does_not_write_is_never_refused(client, method, headers):
    assert client.request(method, "/api/auth/status", headers=headers).status_code in (200, 405)


def test_tests_speak_as_a_page_of_the_application_unless_they_say_otherwise():
    assert TestClient(app).headers["Sec-Fetch-Site"] == "same-origin"
    assert TestClient(app).post(REPORT, content="illisible").status_code == 400


@pytest.mark.parametrize(
    ("origin", "status"),
    [
        pytest.param(ALLOWED_ORIGIN, 400, id="origine que la route admet par CORS"),
        pytest.param("https://ailleurs.example.org", 403, id="origine hors liste"),
    ],
)
def test_the_query_route_takes_a_write_from_an_origin_of_its_cors_list_only(mocker, client, origin, status):
    mocker.patch.object(config, "CORS_ALLOWED_ORIGINS", {ALLOWED_ORIGIN})

    response = client.post("/api/query", content="{}", headers={"Origin": origin, "Sec-Fetch-Site": "cross-site"})

    assert response.status_code == status


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({"Origin": "http://testserver"}, id="Origin égal à Host"),
        pytest.param({"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}, id="page de l'application"),
    ],
)
def test_the_query_route_takes_a_write_of_the_application_whose_own_origin_is_not_listed(mocker, client, headers):
    mocker.patch.object(config, "CORS_ALLOWED_ORIGINS", {ALLOWED_ORIGIN})

    response = client.post("/api/query", content="{}", headers=headers)

    assert (response.status_code, response.json()) == (400, {"error": "JSON body required"})
    assert "access-control-allow-origin" not in response.headers


def test_an_origin_of_the_cors_list_writes_nowhere_but_on_the_query_route(mocker, client):
    mocker.patch.object(config, "CORS_ALLOWED_ORIGINS", {ALLOWED_ORIGIN})

    response = client.post(REPORT, content="{}", headers={"Origin": ALLOWED_ORIGIN, "Sec-Fetch-Site": "cross-site"})

    assert (response.status_code, response.json()) == (403, REFUSAL)


@pytest.mark.parametrize("headers", FORGED)
def test_in_app_mode_a_forged_write_is_refused_with_the_session_of_the_person(app_mode, client, seen, headers):
    response = client.post(REPORT, content="{}", headers=signed_in_as(MEMBER) | headers)

    assert (response.status_code, response.json()) == (403, REFUSAL)
    seen.assert_not_called()


def test_in_app_mode_the_page_writes_with_its_session_and_an_anonymous_write_is_sent_to_login(app_mode, client):
    page = {"Sec-Fetch-Site": "same-origin"}

    assert client.post(REPORT, content="illisible", headers=signed_in_as(MEMBER) | page).status_code == 400
    assert client.post(REPORT, content="illisible", headers=page).status_code == 401
    assert client.post(REPORT, content="illisible").status_code == 401


def test_in_app_mode_another_site_cannot_sign_the_person_out(app_mode, client):
    cookie = signed_in_as(MEMBER)

    forged = client.post("/logout", headers=cookie | {"Sec-Fetch-Site": "same-site"})
    own = client.post("/logout", headers=cookie | {"Sec-Fetch-Site": "same-origin"})

    assert forged.status_code == 403
    assert "set-cookie" not in forged.headers
    assert (own.status_code, own.headers["location"]) == (303, "/logout")
