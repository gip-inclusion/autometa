"""La connexion par Autometa sur l'application entière : le flux, la page, la ligne users."""

import pytest
from sqlalchemy import select
from starlette.testclient import TestClient

from tests.module_copy import module_copy
from tests.signed_in import signed_in_as
from tests.test_login import MEMBER, sign_in
from web import identity
from web.database import store
from web.db import get_db
from web.models import User

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

BROWSER = {"Accept": "text/html"}


def test_the_stream_of_a_conversation_passes_the_gate_with_a_session_and_not_without(app_mode, client):
    conv = store.create_conversation(user_id=MEMBER)
    store.add_message(conv.id, "user", "Bonjour")
    store.add_message(conv.id, "assistant", "Bonjour ! Que puis-je faire ?")
    path = f"/api/conversations/{conv.id}/stream"

    with client.stream("GET", path, headers=signed_in_as(MEMBER)) as response:
        events = [line for line in response.iter_lines() if line.startswith("event:")]

    assert response.headers["content-type"].startswith("text/event-stream")
    assert events[-1] == "event: done"
    assert "event: blocks" in events
    assert client.get(path).status_code == 401


def test_signing_in_writes_the_person_with_the_name_of_the_identity_token(app_mode, app):
    client = TestClient(app, follow_redirects=False)

    assert sign_in(client, MEMBER, wanted="/").status_code == 303

    with get_db() as session:
        assert session.scalars(select(User.name).where(User.email == MEMBER)).one() == "Alice Martin"
    page = client.get("/", headers=BROWSER)
    assert page.status_code == 200
    assert "Alice Martin" in page.text
    assert 'action="/logout"' in page.text
    assert "Se déconnecter" in page.text


def test_behind_the_proxy_the_page_offers_no_logout(client):
    page = client.get("/", headers=signed_in_as(MEMBER) | BROWSER)

    assert page.status_code == 200
    assert "Se déconnecter" not in page.text


def test_a_session_that_ended_sends_the_page_back_to_login_and_refuses_its_requests(app_mode, client, mocker):
    cookie = signed_in_as(MEMBER)
    module_copy(mocker, identity, "time", time=mocker.Mock(return_value=9e12))

    page = client.get("/c/new", headers=cookie | BROWSER, follow_redirects=False)

    assert (page.status_code, page.headers["location"]) == (303, "/login?next=%2Fc%2Fnew")
    assert client.get("/api/conversations/running", headers=cookie).status_code == 401
