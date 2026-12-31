"""Tests for web/routes/conversations.py — ownership and permission rules."""

import re

import pytest
from starlette.testclient import TestClient

from web.config import ADMIN_USERS
from web.database import store
from web.db import get_db
from web.models import Tag
from web.routes import conversations

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ALICE = "alice@example.com"
BOB = "bob@example.com"
ADMIN = ADMIN_USERS[0]


def headers(email=ALICE):
    return {"X-Forwarded-Email": email}


def make_tag(name, type="product", label=None):
    with get_db() as session:
        session.add(Tag(name=name, type=type, label=label or name))


def test_create_conversation_owned_by_current_user(client):
    r = client.post("/api/conversations", headers=headers())
    assert r.status_code == 200
    conv = store.get_conversation(r.json()["id"])
    assert conv.user_id == ALICE


def test_list_conversations_only_own(client):
    own = store.create_conversation(user_id=ALICE)
    other = store.create_conversation(user_id=BOB)

    ids = [c["id"] for c in client.get("/api/conversations", headers=headers()).json()["conversations"]]

    assert own.id in ids
    assert other.id not in ids


@pytest.mark.parametrize(
    "owner,viewer,is_owner",
    [
        (ALICE, ALICE, True),
        (ALICE, BOB, False),
        (None, BOB, False),
    ],
)
def test_get_conversation_shared_read_with_is_owner_flag(client, owner, viewer, is_owner):
    conv = store.create_conversation(user_id=owner)

    r = client.get(f"/api/conversations/{conv.id}", headers=headers(viewer))

    assert r.status_code == 200
    assert (r.json()["is_owner"], r.json()["can_write"]) == (is_owner, is_owner)


def test_get_conversation_not_found(client):
    r = client.get("/api/conversations/nope", headers=headers())

    assert r.status_code == 404


def test_delete_conversation_denied_for_non_owner(client):
    conv = store.create_conversation(user_id=ALICE)

    r = client.delete(f"/api/conversations/{conv.id}", headers=headers(BOB))

    assert r.status_code == 403
    assert store.get_conversation(conv.id) is not None


@pytest.mark.parametrize("deleter", [ALICE, ADMIN])
def test_delete_conversation_allowed_for_owner_and_admin(client, deleter):
    conv = store.create_conversation(user_id=ALICE)

    r = client.delete(f"/api/conversations/{conv.id}", headers=headers(deleter))

    assert r.status_code == 200
    assert store.get_conversation(conv.id) is None


def test_pin_requires_admin(client):
    conv = store.create_conversation(user_id=ALICE)

    r = client.post(f"/api/conversations/{conv.id}/pin", headers=headers(ALICE))

    assert r.status_code == 403


def test_pin_and_unpin_as_admin(client):
    conv = store.create_conversation(user_id=ALICE)

    r = client.post(f"/api/conversations/{conv.id}/pin", headers=headers(ADMIN), json={"label": "Suivi"})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "label": "Suivi"}

    r = client.delete(f"/api/conversations/{conv.id}/pin", headers=headers(ADMIN))
    assert r.json() == {"ok": True}


def test_unpin_requires_admin(client):
    conv = store.create_conversation(user_id=ALICE)

    r = client.delete(f"/api/conversations/{conv.id}/pin", headers=headers(ALICE))

    assert r.status_code == 403


def test_fork_creates_copy_owned_by_forker(client):
    conv = store.create_conversation(user_id=ALICE)
    store.add_message(conv.id, "user", "question")

    r = client.post(f"/api/conversations/{conv.id}/fork", headers=headers(BOB))

    assert r.status_code == 200
    forked = store.get_conversation(r.json()["id"], include_messages=True)
    assert forked.user_id == BOB
    assert forked.forked_from == conv.id
    assert [m.content for m in forked.messages] == ["question"]


@pytest.mark.parametrize("body", ['{"question": "soon"}', "[1]", "not json"])
def test_a_stop_whose_question_cannot_be_read_is_refused_and_stops_nothing(client, body):
    conv = store.create_conversation(user_id=ALICE)
    store.start_turn(conv.id, "q0")

    r = client.post(f"/api/conversations/{conv.id}/cancel", headers=headers(), content=body)

    assert r.status_code == 400
    assert store.get_conversation(conv.id).needs_response


def test_a_stop_naming_the_question_of_a_turn_that_ended_leaves_the_running_one(client):
    conv = store.create_conversation(user_id=ALICE)
    ended = store.start_turn(conv.id, "q0")
    store.close_turn(conv.id, "failed")
    running = store.start_turn(conv.id, "q1")

    r = client.post(f"/api/conversations/{conv.id}/cancel", headers=headers(), json={"question": ended.id})

    assert r.json() == {"status": "not_running"}
    assert store.get_conversation(conv.id).needs_response

    r = client.post(f"/api/conversations/{conv.id}/cancel", headers=headers(), json={"question": str(running.id)})

    assert r.json()["status"] == "cancelled"
    assert not store.get_conversation(conv.id).needs_response


def test_cancel_idle_conversation_is_noop(client):
    conv = store.create_conversation(user_id=ALICE)

    r = client.post(f"/api/conversations/{conv.id}/cancel", headers=headers())

    assert r.json() == {"status": "not_running"}


@pytest.mark.parametrize(
    "payload,expected_error",
    [
        ({}, "Missing 'tags' field"),
        ({"tags": "emplois"}, "'tags' must be a list"),
    ],
)
def test_set_tags_validates_payload(client, payload, expected_error):
    conv = store.create_conversation(user_id=ALICE)

    r = client.put(f"/api/conversations/{conv.id}/tags", headers=headers(), json=payload)

    assert r.status_code == 400
    assert r.json()["error"] == expected_error


def test_set_tags_keeps_known_tags_only(client):
    make_tag("emplois")
    conv = store.create_conversation(user_id=ALICE)

    r = client.put(f"/api/conversations/{conv.id}/tags", headers=headers(), json={"tags": ["emplois", "inconnu"]})

    assert r.status_code == 200
    assert [t["name"] for t in r.json()["tags"]] == ["emplois"]


@pytest.fixture
def submit_mock(mocker):
    mocker.patch("web.routes.conversations.generate_conversation_title")
    mocker.patch("web.routes.conversations.generate_conversation_tags")
    runner = mocker.patch("web.routes.conversations.runner")
    runner.submit = mocker.AsyncMock()
    return runner.submit


def test_send_message_denied_for_non_owner(client, submit_mock):
    conv = store.create_conversation(user_id=ALICE)

    r = client.post(f"/api/conversations/{conv.id}/messages", headers=headers(BOB), json={"content": "hi"})

    assert r.status_code == 403
    submit_mock.assert_not_called()


def test_send_message_requires_content(client, submit_mock):
    conv = store.create_conversation(user_id=ALICE)

    r = client.post(f"/api/conversations/{conv.id}/messages", headers=headers(), json={})

    assert r.status_code == 400


def test_a_message_sent_while_a_turn_runs_waits_for_its_end_whatever_the_page_knew(client, submit_mock, mocker):
    mocker.patch("web.routes.conversations.runner.notify", new=mocker.AsyncMock())
    conv = store.create_conversation(user_id=ALICE)
    store.update_conversation(conv.id, needs_response=True)

    r = client.post(f"/api/conversations/{conv.id}/messages", headers=headers(), json={"content": "hi"})

    assert (r.status_code, r.json()["status"]) == (200, "queued")
    assert [e["content"] for e in store.pending_messages(conv.id)] == ["hi"]
    assert store.get_conversation(conv.id).messages == []
    submit_mock.assert_not_called()


def test_relaunch_conflict_while_running(client, submit_mock):
    conv = store.create_conversation(user_id=ALICE)
    store.add_message(conv.id, "user", "hi")
    store.update_conversation(conv.id, needs_response=True)

    r = client.post(f"/api/conversations/{conv.id}/relaunch", headers=headers(ADMIN_USERS[0]))

    assert r.status_code == 409
    assert r.json()["code"] == "conversation_running"
    submit_mock.assert_not_called()


def test_send_message_persists_and_submits(client, submit_mock):
    conv = store.create_conversation(user_id=ALICE)

    r = client.post(f"/api/conversations/{conv.id}/messages", headers=headers(), json={"content": "salut"})

    assert r.status_code == 200
    assert r.json()["status"] == "started"

    updated = store.get_conversation(conv.id, include_messages=True)
    submit_mock.assert_awaited_once_with(conv.id, updated.messages[0].id, "salut")
    assert updated.needs_response
    assert updated.session_id
    assert [m.content for m in updated.messages] == ["salut"]


@pytest.mark.parametrize(
    "forged",
    [
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Origin": "https://statistiques.example.org"},
    ],
    ids=["site frère", "autre site", "Origin étranger sans Sec-Fetch-Site"],
)
def test_a_message_forged_from_another_site_is_refused_and_nothing_is_written(app, submit_mock, forged):
    conv = store.create_conversation(user_id=ALICE)
    browser = TestClient(app, headers={"Cookie": "_oauth2_proxy=session", "Content-Type": "text/plain"})

    r = browser.post(
        f"/api/conversations/{conv.id}/messages", headers=headers() | forged, content='{"content": "salut"}'
    )

    assert (r.status_code, r.json()) == (403, {"detail": "requête venue d'une autre origine"})
    submit_mock.assert_not_called()
    updated = store.get_conversation(conv.id, include_messages=True)
    assert (updated.messages, updated.needs_response) == ([], False)


def test_the_same_message_sent_by_the_page_is_written(app, submit_mock):
    conv = store.create_conversation(user_id=ALICE)
    browser = TestClient(app, headers={"Cookie": "_oauth2_proxy=session", "Content-Type": "text/plain"})

    r = browser.post(
        f"/api/conversations/{conv.id}/messages",
        headers=headers() | {"Sec-Fetch-Site": "same-origin"},
        content='{"content": "salut"}',
    )

    assert r.status_code == 200
    assert [m.content for m in store.get_conversation(conv.id, include_messages=True).messages] == ["salut"]


@pytest.mark.parametrize(
    ("earlier", "opening", "ending"),
    [
        (
            [],
            "You are editing a knowledge file.",
            "Current content of x.md:\n---\nvoir {staged_path}\n---\n\nUser request: ajoute",
        ),
        (["avant"], "(Reminder: write changes to ", "\n\nUser request: ajoute"),
    ],
    ids=["first message", "later message"],
)
def test_a_knowledge_conversation_tells_the_agent_where_to_write(
    client, submit_mock, mocker, tmp_path, earlier, opening, ending
):
    mocker.patch("web.routes.conversations.KNOWLEDGE_ROOT", tmp_path)
    (tmp_path / "x.md").write_text("voir {staged_path}")
    conv = store.create_conversation(user_id=ALICE, conv_type="knowledge", file_path="x.md")
    for text in earlier:
        store.add_message(conv.id, "user", text)

    client.post(f"/api/conversations/{conv.id}/messages", headers=headers(), json={"content": "ajoute"})

    sent = submit_mock.await_args.args[2]
    assert sent.startswith(opening)
    assert sent.endswith(ending)


def test_the_first_message_titles_the_conversation(mocker):
    mocker.patch.object(conversations.threading, "Thread", side_effect=lambda target, daemon: mocker.Mock(start=target))
    ask = mocker.patch.object(conversations.llm, "generate_text", return_value="Candidats en Bretagne")
    conv = store.create_conversation(user_id=ALICE)

    conversations.generate_conversation_title("combien de candidats en Bretagne ?", conv.id)

    assert ask.call_args.args[0].endswith("de cette demande:\n\ncombien de candidats en Bretagne ?")
    assert store.get_conversation(conv.id).title == "Candidats en Bretagne"


def test_generate_title_asks_for_a_short_title_from_the_whole_conversation(client, mocker):
    ask = mocker.patch.object(conversations.llm, "generate_text", return_value='"Candidats en Bretagne"')
    conv = store.create_conversation(user_id=ALICE)
    store.add_message(conv.id, "user", "combien de candidats ?")
    store.add_message(conv.id, "assistant", "42")

    client.post(f"/api/conversations/{conv.id}/generate-title", headers=headers())

    assert ask.call_args.args[0].startswith("Ecris un titre court et direct (6-10 mots)")
    assert ask.call_args.args[0].endswith("\n\nMessage utilisateur 1: combien de candidats ?\n\nDerniere reponse: 42")
    assert store.get_conversation(conv.id).title == "Candidats en Bretagne"


@pytest.mark.parametrize("title, status", [("a" * 200, 200), ("a" * 201, 400), (12, 400)])
def test_a_title_is_a_text_of_at_most_200_characters(client, title, status):
    conv = store.create_conversation(user_id=ALICE)
    store.update_conversation(conv.id, title="Avant")

    r = client.patch(f"/api/conversations/{conv.id}", json={"title": title}, headers=headers())

    assert r.status_code == status
    assert r.json() == ({"title": title} if status == 200 else {"error": "Le titre doit faire 200 caractères au plus."})
    assert store.get_conversation(conv.id).title == (title if status == 200 else "Avant")


def test_auth_status_reports_backend(client):
    r = client.get("/api/auth/status")

    assert r.status_code == 200
    body = r.json()
    assert {"backend", "auth_required", "authenticated"} <= set(body)


def send(client, content):
    return client.post(
        f"/api/conversations/{store.create_conversation(user_id=ALICE).id}/messages",
        headers=headers(),
        json={"content": content},
    )


def stored_messages(submit_mock):
    conv_id = submit_mock.call_args.args[0]
    return [m.content for m in store.get_conversation(conv_id, include_messages=True).messages]


def test_dod_1_send_message_injects_job_mention_context(client, submit_mock, mocker):
    build = mocker.patch("web.routes.conversations.job_mentions.build_context", return_value="[job]\n\nUser request: ")

    assert send(client, "relance @veille-dora").status_code == 200

    build.assert_called_once_with("relance @veille-dora")
    assert submit_mock.call_args.args[2] == "[job]\n\nUser request: relance @veille-dora"
    assert stored_messages(submit_mock) == ["relance @veille-dora"]


def test_send_message_goes_without_job_context_over_budget(client, submit_mock, mocker):
    def over_budget(coro, timeout):
        coro.close()
        raise TimeoutError

    wait_for = mocker.patch("web.routes.conversations.asyncio.wait_for", side_effect=over_budget)

    assert send(client, "relance @veille-dora").status_code == 200

    assert wait_for.call_args.kwargs == {"timeout": 5}
    assert submit_mock.call_args.args[2] == "relance @veille-dora"


def test_an_unexpected_job_context_error_releases_the_turn_and_says_so_in_the_thread(client, submit_mock, mocker):
    mocker.patch("web.routes.conversations.job_mentions.build_context", side_effect=RuntimeError("bug"))
    conv_id = store.create_conversation(user_id=ALICE).id

    with pytest.raises(RuntimeError):
        client.post(f"/api/conversations/{conv_id}/messages", headers=headers(), json={"content": "@veille-dora"})

    conv = store.get_conversation(conv_id)
    assert not conv.needs_response
    assert conv.messages[-1].content.strip() == "*Une erreur s'est produite, merci de réessayer.*"
    submit_mock.assert_not_called()


def test_an_unexpected_job_context_error_leaves_alone_the_turn_a_resend_opened_meanwhile(client, submit_mock, mocker):
    conv_id = store.create_conversation(user_id=ALICE).id

    def stopped_and_resent(content):
        store.close_turn(conv_id, "stopped")
        store.start_turn(conv_id, "renvoyé")
        raise RuntimeError("bug")

    mocker.patch("web.routes.conversations.job_mentions.build_context", side_effect=stopped_and_resent)

    with pytest.raises(RuntimeError):
        client.post(f"/api/conversations/{conv_id}/messages", headers=headers(), json={"content": "@veille-dora"})

    assert store.get_conversation(conv_id).needs_response


def test_dod_3_send_message_with_unknown_mention_goes_as_written(client, submit_mock, mocker):
    jobs = mocker.patch("lib.job_mentions.jobs")
    jobs.list_pipelines.return_value = [{"id": "p1", "name": "veille-dora", "system_prompt": "x"}]

    assert send(client, "et @inconnu ?").status_code == 200

    assert submit_mock.call_args.args[2] == "et @inconnu ?"
    assert stored_messages(submit_mock) == ["et @inconnu ?"]


def test_dod_4_send_message_with_mention_launches_nothing(client, submit_mock, mocker):
    jobs = mocker.patch("lib.job_mentions.jobs")
    jobs.list_pipelines.return_value = [{"id": "p1", "name": "veille-dora", "system_prompt": "x"}]
    jobs.list_runs.return_value = []
    trigger = mocker.patch("lib.jobs.trigger_run")

    assert send(client, "relance @veille-dora").status_code == 200

    assert "« oui » explicite" in submit_mock.call_args.args[2]
    trigger.assert_not_called()
    jobs.trigger_run.assert_not_called()


ANSWER = "## Titre\n\n| a | b |\n|---|---|\n| 1 | 2 |"


def answered_conversation() -> tuple[str, str]:
    conv = store.create_conversation(user_id=ALICE)
    store.add_message(conv.id, "user", "Question")
    return conv.id, str(store.add_message(conv.id, "assistant", ANSWER).id)


def test_thread_messages_leave_out_the_text_of_results_that_called_no_api():
    conv_id, answer = answered_conversation()
    store.add_message(conv_id, "tool_use", '{"tool": "Bash"}')
    store.add_message(conv_id, "tool_result", "sortie volumineuse")
    called = store.add_message(conv_id, "tool_result", '{"output": "x", "api_calls": []}')

    found = store.get_thread_messages(conv_id)

    assert [(kind, content) for _, kind, content in found] == [
        ("user", "Question"),
        ("assistant", ANSWER),
        ("tool_use", '{"tool": "Bash"}'),
        ("tool_result", ""),
        ("tool_result", '{"output": "x", "api_calls": []}'),
    ]
    assert found[1][0] == int(answer)
    assert store.get_thread_messages(conv_id, called.id) == [found[-1]]
    assert store.get_message_kinds(conv_id) == [(message_id, kind) for message_id, kind, _ in found]


def tooled_conversation() -> tuple[str, list[int]]:
    conv = store.create_conversation(user_id=ALICE)
    stored = [
        ("user", "Question"),
        ("tool_use", '{"tool": "Bash", "category": "Shell: echo", "input": {"command": "' + "x" * 600 + '"}}'),
        ("tool_result", '{"tool": "Bash", "output": "' + "sortie volumineuse " * 500 + '"}'),
        ("tool_use", '{"tool": "Bash", "category": "API: Matomo", "input": {"command": "curl"}}'),
        (
            "tool_result",
            '{"output": {"output": "' + "y" * 600 + '"}, "api_calls": [{"source": "matomo", "method": "M.get"}]}',
        ),
        ("assistant", ANSWER),
    ]
    return conv.id, [store.add_message(conv.id, kind, content).id for kind, content in stored]


def test_the_page_gives_any_reader_the_pills_of_the_tool_calls_without_their_outputs(client):
    conv_id, ids = tooled_conversation()

    page = client.get(f"/c/{conv_id}", headers=headers(BOB)).text

    assert re.findall(r'class="action-pill[^"]*" data-action-index="(\d+)" data-msg-id="(\d+)"( data-data)?', page) == [
        ("1", str(ids[2]), ""),
        ("2", str(ids[4]), " data-data"),
    ]
    assert f'<div class="action-kv-value">{"x" * 500}...</div>' in page
    assert f'data-whole="/api/conversations/{conv_id}/messages/{ids[1]}/value?input=command"' in page
    assert f'<div class="action-kv-value">{"y" * 500}...</div>' in page
    assert f'data-whole="/api/conversations/{conv_id}/messages/{ids[4]}/value"' in page
    assert "sortie volumineuse" not in page
    assert page.count('<span class="action-footnote" data-action-index=') == 2


def test_a_value_is_read_whole_from_its_own_conversation_only(client):
    conv_id, ids = tooled_conversation()
    other, _ = tooled_conversation()
    address = f"/api/conversations/{conv_id}/messages"

    command = client.get(f"{address}/{ids[1]}/value", params={"input": "command"}, headers=headers(BOB))
    output = client.get(f"{address}/{ids[2]}/value", headers=headers(BOB))
    statuses = [
        client.get(url, headers=headers()).status_code
        for url in (
            f"/api/conversations/{other}/messages/{ids[2]}/value",
            f"{address}/999999999/value",
            f"{address}/{ids[1]}/value?input=absente",
            f"{address}/{ids[4]}/value?sql=0",
        )
    ]

    assert command.json() == {"text": "x" * 600}
    assert output.json()["text"].count("sortie volumineuse") == 500
    assert statuses == [404, 404, 404, 404]


def test_the_full_conversation_still_carries_every_message_whole(client):
    conv_id, ids = tooled_conversation()

    messages = client.get(f"/api/conversations/{conv_id}", headers=headers()).json()["messages"]

    assert [m["id"] for m in messages] == ids
    assert messages[2]["content"].count("sortie volumineuse") == 500


def test_a_stored_half_character_pair_breaks_neither_the_value_nor_the_page(client):
    conv = store.create_conversation(user_id=ALICE)
    store.add_message(conv.id, "user", "Question \\ud83d")
    call = store.add_message(conv.id, "tool_use", '{"tool": "T", "input": {"texte": "coupé \\ud83d"}}')
    store.add_message(conv.id, "tool_result", '{"output": "coupé \\ud83d", "api_calls": [{"source": "matomo"}]}')
    store.add_message(conv.id, "assistant", "Réponse \\ud83d")

    whole = client.get(f"/api/conversations/{conv.id}/messages/{call.id}/value?input=texte", headers=headers())
    page = client.get(f"/c/{conv.id}", headers=headers())

    assert (whole.status_code, page.status_code) == (200, 200)
    assert whole.json() == {"text": "coupé \ufffd"}
    assert page.text.count('<div class="action-kv-value">coupé \ufffd</div>') == 2
