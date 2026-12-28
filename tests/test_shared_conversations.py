"""Tests for shared conversation access.

Users can share conversation links (containing UUIDs) with others.
When accessing a shared conversation:
- The conversation is viewable (read-only)
- The owner's email is shown in the header
- The chat input is disabled/hidden
- Users cannot send new messages to shared conversations
"""

import pytest

from web.can import REFUSED

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]


@pytest.fixture
def owner_client(app):
    from starlette.testclient import TestClient

    return TestClient(app)


@pytest.fixture
def guest_client(app):
    from starlette.testclient import TestClient

    return TestClient(app)


@pytest.fixture
def conversation(app, owner_client):
    from web.database import store

    # Create conversation as owner
    conv = store.create_conversation(user_id="owner@example.com")
    store.add_message(conv.id, "user", "Hello, this is a test message")
    store.add_message(conv.id, "assistant", "Hello! I'm here to help.")
    return conv


@pytest.fixture
def stuck_conversation(app):
    from web.database import store

    conv = store.create_conversation(user_id="owner@example.com")
    store.add_message(conv.id, "user", "Hello")
    store.add_message(conv.id, "assistant", "Hi there!")
    store.add_message(conv.id, "user", "Do the thing please")
    return conv


def test_shared_access_guest_can_view_shared_conversation(app, guest_client, conversation):
    """Guest can view a conversation owned by someone else."""
    response = guest_client.get(
        f"/c/{conversation.id}",
        headers={"X-Forwarded-Email": "guest@example.com"},
    )
    assert response.status_code == 200
    # Should show owner's email
    assert b"owner@example.com" in response.content
    assert b"Conversation de" in response.content


def test_shared_access_guest_sees_readonly_chat_bar(app, guest_client, conversation):
    """Guest sees read-only chat bar instead of input."""
    response = guest_client.get(
        f"/c/{conversation.id}",
        headers={"X-Forwarded-Email": "guest@example.com"},
    )
    assert response.status_code == 200
    assert b"Lecture seule. Dupliquez la conversation" in response.content
    assert b'id="chatInput"' not in response.content


def test_shared_access_owner_sees_chat_input(app, owner_client, conversation):
    """Owner sees the chat input, not read-only bar."""
    response = owner_client.get(
        f"/c/{conversation.id}",
        headers={"X-Forwarded-Email": "owner@example.com"},
    )
    assert response.status_code == 200
    assert b"Lecture seule. Dupliquez la conversation" not in response.content
    assert b'id="chatInput"' in response.content


def test_shared_access_nonexistent_conversation_redirects(app, guest_client):
    """Accessing a non-existent conversation redirects to list."""
    response = guest_client.get(
        "/c/nonexistent-uuid",
        headers={"X-Forwarded-Email": "guest@example.com"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert response.headers["location"] == "/conversations?show=convos"


def test_shared_api_owner_can_get_conversation(app, owner_client, conversation):
    """Owner can GET their conversation via API."""
    response = owner_client.get(
        f"/api/conversations/{conversation.id}",
        headers={"X-Forwarded-Email": "owner@example.com"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == conversation.id
    assert data["is_owner"] is True


def test_shared_api_guest_can_get_conversation(app, guest_client, conversation):
    """Guest can GET a shared conversation via API."""
    response = guest_client.get(
        f"/api/conversations/{conversation.id}",
        headers={"X-Forwarded-Email": "guest@example.com"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == conversation.id
    assert data["is_owner"] is False


def test_shared_api_guest_cannot_send_message(app, guest_client, conversation):
    """Guest cannot send messages to a shared conversation."""
    response = guest_client.post(
        f"/api/conversations/{conversation.id}/messages",
        json={"content": "I want to add a message"},
        headers={
            "X-Forwarded-Email": "guest@example.com",
            "Content-Type": "application/json",
        },
    )
    assert response.status_code == 403
    assert response.json() == {"error": REFUSED}


def test_shared_api_owner_can_send_message(app, owner_client, conversation):
    """Owner can send messages to their conversation."""
    response = owner_client.post(
        f"/api/conversations/{conversation.id}/messages",
        json={"content": "Another message from owner"},
        headers={
            "X-Forwarded-Email": "owner@example.com",
            "Content-Type": "application/json",
        },
    )
    # Should succeed (or return 409 if already running, which is OK)
    assert response.status_code in (200, 409)


def test_shared_api_returns_messages_for_shared_conversation(app, guest_client, conversation):
    """API returns all messages for shared conversation."""
    response = guest_client.get(
        f"/api/conversations/{conversation.id}",
        headers={"X-Forwarded-Email": "guest@example.com"},
    )
    assert response.status_code == 200
    data = response.json()
    assert len(data["messages"]) == 2
    assert data["messages"][0]["content"] == "Hello, this is a test message"
    assert data["messages"][1]["content"] == "Hello! I'm here to help."


def test_relaunch_admin_sees_relaunch_button(app, guest_client, stuck_conversation):
    """Admin viewing a stuck shared conversation sees the Relancer button."""
    response = guest_client.get(
        f"/c/{stuck_conversation.id}",
        headers={"X-Forwarded-Email": "admin@localhost"},
    )
    assert response.status_code == 200
    assert "Relancer" in response.text


def test_relaunch_non_admin_does_not_see_relaunch(app, guest_client, stuck_conversation):
    """Non-admin guest does not see the Relancer button."""
    response = guest_client.get(
        f"/c/{stuck_conversation.id}",
        headers={"X-Forwarded-Email": "guest@example.com"},
    )
    assert response.status_code == 200
    assert 'id="relaunchBtn"' not in response.text
    assert "Lecture seule. Dupliquez la conversation" in response.text


def test_relaunch_owner_does_not_see_relaunch(app, owner_client, stuck_conversation):
    """Owner sees the normal chat input, not the relaunch button."""
    response = owner_client.get(
        f"/c/{stuck_conversation.id}",
        headers={"X-Forwarded-Email": "owner@example.com"},
    )
    assert response.status_code == 200
    assert 'id="relaunchBtn"' not in response.text
    assert b'id="chatInput"' in response.content


def test_relaunch_no_relaunch_when_last_message_is_assistant(app, guest_client, conversation):
    """No relaunch button when last message is from assistant (conversation completed)."""
    response = guest_client.get(
        f"/c/{conversation.id}",
        headers={"X-Forwarded-Email": "admin@localhost"},
    )
    assert response.status_code == 200
    assert 'id="relaunchBtn"' not in response.text


@pytest.mark.parametrize(
    ("access", "from_slack", "outcome", "shown"),
    [
        ("shared", False, "failed", True),
        ("shared", False, "clean", False),
        ("shared", False, "stopped", False),
        ("shared", True, "failed", False),
        ("open", False, "failed", False),
    ],
    ids=["failed", "answered", "stopped", "from Slack", "the admin can write"],
)
def test_an_admin_who_cannot_write_may_relaunch_a_turn_closed_on_a_note(
    app, guest_client, access, from_slack, outcome, shown
):
    from web.database import store

    conv = store.create_conversation(
        user_id="owner@example.com", slack_thread=("C0RELAUNCH", "1.0") if from_slack else None
    )
    store.start_turn(conv.id, "Do the thing please")
    store.close_turn(conv.id, outcome, note="*Une note.*")
    store.update_conversation(conv.id, access=access)

    page = guest_client.get(f"/c/{conv.id}", headers={"X-Forwarded-Email": "admin@localhost"}).text

    assert ('id="relaunchBtn"' in page) is shown
    assert ('id="chatInput"' in page) is (access == "open")


def test_relaunch_api_works_for_admin(app, guest_client, stuck_conversation):
    """Admin can relaunch via API."""
    response = guest_client.post(
        f"/api/conversations/{stuck_conversation.id}/relaunch",
        headers={"X-Forwarded-Email": "admin@localhost"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "relaunched"


def test_relaunch_api_denied_for_non_admin(app, guest_client, stuck_conversation):
    """Non-admin cannot relaunch via API."""
    response = guest_client.post(
        f"/api/conversations/{stuck_conversation.id}/relaunch",
        headers={"X-Forwarded-Email": "guest@example.com"},
    )
    assert response.status_code == 403


def test_relaunch_api_denied_if_already_running(app, guest_client, stuck_conversation):
    """Cannot relaunch if conversation is already running."""
    from web.database import store

    store.update_conversation(stuck_conversation.id, needs_response=True)
    response = guest_client.post(
        f"/api/conversations/{stuck_conversation.id}/relaunch",
        headers={"X-Forwarded-Email": "admin@localhost"},
    )
    assert response.status_code == 409
