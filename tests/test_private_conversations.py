"""Une conversation privée ne se montre qu'à ses membres : listes, recherches, suggestions, alertes, tables de suivi."""

import math
import re
import threading
import time

import pytest
from sqlalchemy import select, text

from lib import failure_detection, tag_suggestions
from skills import conversation_history as history
from tests.identity import signed_in
from web import access, config, sharing
from web.database import store
from web.db import get_db, get_engine
from web.helpers import list_knowledge_files, new_conv_id, utcnow
from web.models import Conversation, ConversationMessageEmbedding, Tag
from web.stores.conversations import join
from web.stores.turns import CLEAN

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("app")]

OWNER, MEMBER, OTHER, ADMIN = "olga@example.org", "milo@example.org", "theo@example.org", "boss@example.org"
MEMBERS = (OWNER, MEMBER)
OUTSIDERS = (OTHER, ADMIN)
PEOPLE = (*MEMBERS, *OUTSIDERS)
TITLE, TITLE_WORD, SAID_WORD = "Narval ornithorynque", "narval", "pangolins"
SAID = f"Combien de {SAID_WORD} cette année ?"
API = "/api/conversations/{}"


@pytest.fixture(autouse=True)
def outside(mocker):
    mocker.patch("web.config.ADMIN_USERS", [ADMIN])
    mocker.patch("web.routes.conversations.is_embedding_model_ready", return_value=True)
    mocker.patch("web.routes.conversations.embed_query", return_value=vector(0))
    runner = mocker.patch("web.routes.conversations.runner")
    runner.submit = runner.notify = runner.cancel = mocker.AsyncMock()


def conversation(
    level: str = access.RESTRICTED, owner: str = OWNER, member: str | None = MEMBER, title: str = TITLE, **more
) -> str:
    """Une conversation titrée, avec une première demande et, sauf mention contraire, un membre."""
    conv_id = store.create_conversation(user_id=owner, **more).id
    store.update_conversation(conv_id, title=title, access=level)
    store.add_message(conv_id, "user", SAID)
    if member:
        with get_db() as session:
            join(session, session.get(Conversation, conv_id), member)
    return conv_id


def tagged(conv_id: str, name: str) -> str:
    with get_db() as session:
        if not session.scalar(select(Tag.id).where(Tag.name == name)):
            session.add(Tag(name=name, type="theme", label=name.capitalize()))
    store.set_conversation_tags(conv_id, [name])
    return conv_id


def vector(axis: int, towards: float = 0.0) -> list[float]:
    """Un vecteur unitaire sur cet axe, penché de `towards` vers l'axe 0."""
    values = [0.0] * 256
    values[axis], values[0] = 1.0, towards or values[0]
    values[axis] = 1.0
    norm = math.hypot(*values)
    return [v / norm for v in values]


def embedded(conv_id: str, vec: list[float]) -> str:
    message = store.add_message(conv_id, "user", "indexé")
    with get_db() as session:
        session.add(
            ConversationMessageEmbedding(
                message_id=message.id,
                conversation_id=conv_id,
                user_id=OWNER,
                role="user",
                content_hash=f"hash-{message.id}",
                content_length=6,
                message_timestamp=utcnow(),
                embedding_model=config.EMBEDDING_MODEL,
                embedding=vec,
            )
        )
    return conv_id


def page(client, path: str, email: str, **headers) -> str:
    response = client.get(path, headers=signed_in(email)["headers"] | {"Accept": "text/html"} | headers)
    assert response.status_code == 200
    return response.text


def listed(text: str, conv_id: str) -> bool:
    return f'id="conv-{conv_id}"' in text


def as_lists_show(email: str):
    return access.readable_by(email, as_admin=False)


# 1. La liste des conversations


@pytest.mark.parametrize(
    "email, query, shown",
    [
        (OWNER, "", True),
        (MEMBER, "", True),
        (OTHER, "", False),
        (OTHER, "?toutes=1", False),
        (ADMIN, "", False),
        (ADMIN, "?toutes=1", True),
        (OWNER, "?show=convos", True),
        (OTHER, "?show=convos", False),
        (ADMIN, "?show=convos", False),
        (OWNER, "?show=mine", True),
        (MEMBER, "?show=mine", False),
        (OTHER, "?show=mine", False),
        (MEMBER, "?show=shared", True),
        (OWNER, "?show=shared", False),
        (OTHER, "?show=shared", False),
        (ADMIN, "?show=shared", False),
        (ADMIN, "?show=shared&toutes=1", False),
    ],
)
def test_the_list_shows_a_private_conversation_to_its_members_and_to_an_admin_who_asks_for_everything(
    client, email, query, shown
):
    conv_id = conversation()

    text = page(client, f"/conversations{query}", email)

    assert listed(text, conv_id) is shown
    assert (TITLE in text) is (shown or email in MEMBERS)


def test_the_list_marks_a_private_conversation_with_a_lock_and_no_other(client):
    conversation()

    assert "conv-item-lock" in page(client, "/conversations", OWNER)

    store.update_conversation(
        store.list_conversations_with_tags(access.readable_by(OWNER, as_admin=True))[0][0].id, access="shared"
    )

    assert "conv-item-lock" not in page(client, "/conversations", OWNER)


@pytest.mark.parametrize("email", PEOPLE)
def test_the_list_offers_only_an_admin_to_see_every_conversation(client, email):
    assert ('id="everyConversation"' in page(client, "/conversations", email)) is (email == ADMIN)


@pytest.mark.parametrize("query, checked", [("", False), ("?toutes=1", True)])
def test_the_option_to_see_every_conversation_says_whether_it_is_on(client, query, checked):
    box = page(client, f"/conversations{query}", ADMIN).split('id="everyConversation"')[1].split("</label>")[0]

    assert ('type="checkbox" checked' in box) is checked


def test_the_option_is_named_private_conversations_and_marked_for_admins(client):
    box = page(client, "/conversations", ADMIN).split('id="everyConversation"')[1].split("</label>")[0]

    assert "Conversations privées" in box
    assert '<span class="badge badge-xs bg-secondary">ADMIN</span>' in box


# 2. La recherche par mots


@pytest.mark.parametrize("word", [TITLE_WORD, SAID_WORD], ids=["title", "message"])
@pytest.mark.parametrize(
    "email, everything",
    [(OWNER, ""), (MEMBER, ""), (OTHER, ""), (OTHER, "&toutes=1"), (ADMIN, ""), (ADMIN, "&toutes=1")],
)
def test_a_search_finds_a_private_conversation_only_for_who_the_list_shows_it_to(client, word, email, everything):
    conv_id = conversation()
    shown = email in MEMBERS or (email == ADMIN and bool(everything))

    text = page(client, f"/conversations?q={word}{everything}", email)

    assert listed(text, conv_id) is shown
    assert (TITLE in text) is shown


@pytest.mark.parametrize("word", [TITLE_WORD, SAID_WORD], ids=["title", "message"])
@pytest.mark.parametrize("email", PEOPLE)
def test_the_keyword_search_of_the_store_leaves_out_what_the_filter_refuses(word, email):
    private, shared = conversation(), conversation(access.SHARED)

    found = store.search_conversation_ids_by_keyword(word, as_lists_show(email))

    assert set(found) == ({private, shared} if email in MEMBERS else {shared})


@pytest.mark.parametrize("email", PEOPLE)
def test_ranking_given_ids_leaves_out_what_the_filter_refuses(email):
    private, shared = conversation(), conversation(access.SHARED)

    ranked = store.list_ranked_conversations_with_tags([private, shared], as_lists_show(email))

    assert [conv.id for conv, _ in ranked] == ([private, shared] if email in MEMBERS else [shared])


# 3. Les tags et leurs comptes


def tag_counts(readable) -> dict[str, int]:
    used = store.get_used_conversation_tags_by_type(readable)
    return {tag.name: tag.count for tags in used.values() for tag in tags}


@pytest.mark.parametrize("email", PEOPLE)
def test_tag_counts_ignore_the_private_conversations_of_others(email):
    tagged(conversation(), "secret")
    tagged(conversation(), "commun")
    tagged(conversation(access.SHARED), "commun")

    counts = tag_counts(as_lists_show(email))

    assert counts == ({"secret": 1, "commun": 2} if email in MEMBERS else {"commun": 1})


def test_tag_counts_include_every_private_conversation_for_an_admin_who_asks_for_everything():
    tagged(conversation(), "secret")

    assert tag_counts(access.readable_by(ADMIN, as_admin=True)) == {"secret": 1}


@pytest.mark.parametrize("email, query, offered", [(MEMBER, "", True), (OTHER, "", False), (ADMIN, "", False)])
def test_the_list_does_not_offer_a_tag_used_only_by_a_private_conversation_of_others(client, email, query, offered):
    tagged(conversation(), "zibeline")

    assert ("Zibeline" in page(client, f"/conversations{query}", email)) is offered


def test_the_tags_of_the_conversations_shared_with_someone_are_counted_on_these_conversations(client):
    tagged(conversation(access.SHARED, member=MEMBER), "zibeline")
    tagged(conversation(access.SHARED, member=None), "loutre")

    text = page(client, "/conversations?show=shared", MEMBER)

    counts = dict(re.findall(r'data-tag="(zibeline|loutre)">.*?filter-count">(\d+)<', text, re.S))
    assert counts == {"zibeline": "1", "loutre": "0"}


# 4. Les auteurs


@pytest.mark.parametrize("email", PEOPLE)
def test_authors_are_counted_on_the_conversations_the_filter_lets_through(email):
    conversation()
    conversation(owner="lone@example.org", member=None)
    conversation(access.SHARED)

    authors = store.list_conversation_authors(as_lists_show(email))

    assert authors == [{"user_id": OWNER, "count": 2 if email in MEMBERS else 1}]


# 5. Les conversations similaires


def similar(client, conv_id: str, email: str) -> list[str]:
    response = client.get(API.format(conv_id) + "/similar", **signed_in(email))
    assert response.status_code == 200
    return [c["id"] for c in response.json()["conversations"]]


@pytest.mark.parametrize("email", PEOPLE)
def test_a_private_conversation_is_suggested_as_similar_only_to_its_members(client, email):
    current = conversation(access.SHARED)
    private = embedded(conversation(), vector(0))

    assert similar(client, current, email) == ([private] if email in MEMBERS else [])


@pytest.mark.parametrize("email", OUTSIDERS)
def test_nearer_private_conversations_do_not_hide_a_farther_readable_one(client, email):
    current = conversation(access.SHARED)
    for _ in range(4):
        embedded(conversation(), vector(0))
    readable = embedded(conversation(access.SHARED, title="Lisible"), vector(1, towards=2.0))

    assert similar(client, current, email) == [readable]
    assert store.search_conversation_ids_by_embedding(
        vector(0), max_distance=0.75, exclude_id=current, limit=3, readable=as_lists_show(email)
    ) == [readable]


# 6. L'accueil


@pytest.mark.parametrize("email", PEOPLE)
def test_the_home_page_shows_a_pinned_private_conversation_to_whoever_can_read_it(client, email):
    conv_id = conversation()
    store.pin_conversation(conv_id, "Épingle tamanoir")

    text = page(client, "/", email)

    assert (f'href="/c/{conv_id}"' in text) is (email in MEMBERS)
    assert (TITLE in text) is (email in MEMBERS)
    assert "tamanoir" not in text or email in MEMBERS


def test_the_home_page_shows_the_label_of_a_pinned_private_conversation_without_title_to_its_members_only(client):
    conv_id = conversation(title="")
    store.pin_conversation(conv_id, "Épingle tamanoir")

    assert "tamanoir" in page(client, "/", MEMBER)
    assert "tamanoir" not in page(client, "/", OTHER)


@pytest.mark.parametrize("email, kept", [(OWNER, True), (MEMBER, True), (OTHER, False), (ADMIN, False)])
def test_a_favorite_no_longer_shows_a_conversation_that_became_private_to_who_cannot_read_it(client, email, kept):
    conv_id = conversation(access.SHARED)
    store.add_favorite(email, "conversation", conv_id)
    assert TITLE in page(client, "/", email)

    sharing.set_access(conv_id, OWNER, access.RESTRICTED)

    text = page(client, "/", email)
    assert (TITLE in text) is kept
    assert (f"/c/{conv_id}" in text) is kept


# 7. La mise en favori


@pytest.mark.parametrize("email, status", [(OWNER, 200), (MEMBER, 200), (ADMIN, 404), (OTHER, 404)])
def test_a_private_conversation_is_favorited_only_by_its_members(client, email, status):
    favorite = client.post(f"/api/favorites/conversation/{conversation()}", **signed_in(email))
    unknown = client.post(f"/api/favorites/conversation/{new_conv_id()}", **signed_in(email))

    assert favorite.status_code == status
    assert status == 200 or (favorite.status_code, favorite.json()) == (unknown.status_code, unknown.json())
    assert bool(store.list_favorites(email)) is (status == 200)


# 8. Les fiches en cours d'édition


@pytest.mark.parametrize("email, shown", [(OWNER, True), (MEMBER, True), (OTHER, False), (ADMIN, False)])
def test_the_knowledge_page_marks_a_file_as_being_edited_only_for_who_reads_the_private_edit(client, email, shown):
    file_path = store_knowledge_file()
    conversation(conv_type="knowledge", file_path=file_path)

    assert ("En cours d'édition" in page(client, "/knowledge", email)) is shown


def store_knowledge_file() -> str:
    """Le chemin d'une fiche que la page des connaissances liste."""
    return next(f["path"] for files in list_knowledge_files().values() for f in files)


@pytest.mark.parametrize("email", PEOPLE)
def test_active_knowledge_edits_are_listed_through_the_filter(email):
    private = conversation(conv_type="knowledge", file_path="sites/exemple.md")

    edits = store.list_active_knowledge_conversations(as_lists_show(email))

    assert [c.id for c in edits] == ([private] if email in MEMBERS else [])


# 9. Le signalement


@pytest.mark.parametrize("level, told", [(access.RESTRICTED, False), (access.SHARED, True), (access.OPEN, True)])
def test_the_alert_of_a_flag_carries_neither_title_nor_reason_of_a_private_conversation(client, mocker, level, told):
    notify = mocker.patch("web.routes.conversations.notify_alert_channel")
    thread = mocker.patch("web.routes.conversations.threading").Thread
    conv_id = conversation(level)

    r = client.post(API.format(conv_id) + "/flag", data={"reason": "réponse sur les tapirs"}, **signed_in(MEMBER))

    assert r.status_code == 200
    assert thread.call_args.kwargs["target"] is notify
    (text,) = thread.call_args.kwargs["args"]
    assert conv_id in text
    assert (TITLE in text) is told
    assert ("tapirs" in text) is told


# 10. Les tables de suivi


@pytest.fixture
def tracking():
    """Les tables de suivi, vides : elles vivent hors des tables que l'application vide après chaque test."""
    for module in (failure_detection, tag_suggestions):
        module.ensure_schema()
    with get_engine().begin() as conn:
        conn.execute(failure_detection.conversation_failures.delete())
        conn.execute(tag_suggestions.tag_suggestions.delete())


def failure(conv_id: str) -> tuple[str, str, str | None] | None:
    """Ce que le suivi des échecs garde d'une conversation, s'il en garde : son titre, l'extrait, sa propriétaire."""
    table = failure_detection.conversation_failures
    kept = select(table.c.title, table.c.snippet, table.c.user_id).where(table.c.conversation_id == conv_id)
    with get_engine().begin() as conn:
        found = conn.execute(kept).one_or_none()
    return found and tuple(found)


def record_failure(conv_id: str) -> None:
    failure_detection.record_failure(conv_id, TITLE, "désolé", "désolé pour les pangolins", f"/c/{conv_id}", OWNER)


def suggestions(conv_id: str) -> list:
    table = tag_suggestions.tag_suggestions
    with get_engine().begin() as conn:
        return conn.execute(select(table).where(table.c.object_id == conv_id)).all()


def suggest(conv_id: str) -> None:
    table = tag_suggestions.tag_suggestions
    with get_engine().begin() as conn:
        conn.execute(
            table.insert().values(
                object_type="conversation",
                object_id=conv_id,
                title=TITLE,
                suggested_tags=["commun"],
                model="test",
                suggested_at=utcnow(),
            )
        )


@pytest.mark.usefixtures("tracking")
@pytest.mark.parametrize(
    "level, stored",
    [
        (access.RESTRICTED, None),
        (access.SHARED, (TITLE, "désolé pour les pangolins", OWNER)),
        (access.OPEN, (TITLE, "désolé pour les pangolins", OWNER)),
    ],
)
def test_no_failure_is_recorded_of_a_private_conversation(level, stored):
    conv_id = conversation(level)

    record_failure(conv_id)

    assert failure(conv_id) == stored


@pytest.mark.usefixtures("tracking")
def test_hiding_removes_the_failures_already_recorded_of_one_conversation_only():
    hidden, kept = conversation(access.SHARED), conversation(access.SHARED)
    record_failure(hidden)
    record_failure(kept)

    failure_detection.hide(hidden)

    assert failure(hidden) is None
    assert failure(kept) == (TITLE, "désolé pour les pangolins", OWNER)


@pytest.mark.usefixtures("tracking")
@pytest.mark.parametrize("level, forgotten", [(access.RESTRICTED, True), (access.OPEN, False)])
def test_making_a_conversation_private_forgets_what_tracking_tables_kept_of_it(level, forgotten):
    conv_id, other = conversation(access.SHARED), conversation(access.SHARED)
    for each in (conv_id, other):
        record_failure(each)
        suggest(each)

    assert sharing.set_access(conv_id, OWNER, level)

    assert (failure(conv_id) is None) is forgotten
    assert (suggestions(conv_id) == []) is forgotten
    assert failure(other) == (TITLE, "désolé pour les pangolins", OWNER)
    assert len(suggestions(other)) == 1


def tag_all_conversations(conv_id: str) -> None:
    tag_suggestions.run("conversation", apply=False)


def done_or_held(thread: threading.Thread) -> None:
    """Attend que ce fil ait fini, ou qu'il attende un verrou de la base."""
    held = text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'")
    while thread.is_alive():
        with get_engine().connect() as conn:
            if conn.scalar(held):
                return
        time.sleep(0.01)


@pytest.mark.usefixtures("tracking")
@pytest.mark.parametrize(
    ("module", "insert", "write", "kept"),
    [
        (failure_detection, "insert", record_failure, failure),
        (tag_suggestions, "pg_insert", tag_all_conversations, suggestions),
    ],
    ids=["failure", "tag suggestion"],
)
def test_a_trace_being_written_while_its_conversation_turns_private_is_forgotten_too(
    mocker, module, insert, write, kept
):
    conv_id = tagged(conversation(access.SHARED), "zibeline")
    mocker.patch.object(tag_suggestions, "suggest_for", return_value=["zibeline"])
    read, go, built = threading.Event(), threading.Event(), getattr(module, insert)

    def after_reading_the_level(*args):
        read.set()
        go.wait(10)
        return built(*args)

    mocker.patch.object(module, insert, side_effect=after_reading_the_level)
    writer = threading.Thread(target=write, args=(conv_id,))
    turning = threading.Thread(target=sharing.set_access, args=(conv_id, OWNER, access.RESTRICTED))
    writer.start()
    read.wait(10)
    turning.start()
    # Why: rien ne le retenant, le passage en privé finirait ici, effaçant avant que l'écriture ne soit faite.
    done_or_held(turning)
    go.set()
    writer.join(10)
    turning.join(10)

    assert store.get_conversation(conv_id).access == access.RESTRICTED
    assert not kept(conv_id)


def test_a_conversation_is_made_private_where_the_tracking_tables_do_not_exist():
    conv_id = conversation(access.SHARED)
    tables = (failure_detection.conversation_failures, tag_suggestions.tag_suggestions)
    for table in tables:
        table.drop(get_engine(), checkfirst=True)

    try:
        assert sharing.set_access(conv_id, OWNER, access.RESTRICTED)
    finally:
        for module in (failure_detection, tag_suggestions):
            module.ensure_schema()

    assert store.get_conversation(conv_id).access == access.RESTRICTED


@pytest.mark.usefixtures("tracking")
def test_a_tracking_table_that_does_not_exist_leaves_the_other_one_forgotten():
    conv_id = conversation(access.SHARED)
    suggest(conv_id)
    failure_detection.conversation_failures.drop(get_engine(), checkfirst=True)

    try:
        sharing.set_access(conv_id, OWNER, access.RESTRICTED)
    finally:
        failure_detection.ensure_schema()

    assert suggestions(conv_id) == []


# 11. Le tagueur périodique


@pytest.mark.parametrize("level, proposed", [(access.RESTRICTED, False), (access.SHARED, True), (access.OPEN, True)])
def test_the_periodic_tagger_is_given_no_private_conversation(level, proposed):
    conv_id = conversation(level)

    with get_db() as session:
        subjects = [s.object_id for s in tag_suggestions.conversation_subjects(session)]

    assert (conv_id in subjects) is proposed


# 12. L'outil d'historique de l'agent


def run_history(mocker, *argv: str, user: str, current: str | None = None) -> None:
    mocker.patch("web.config.agent_user_email", return_value=user)
    mocker.patch("web.config.agent_conversation_id", return_value=current)
    mocker.patch("sys.argv", ["conversation_history.py", *argv])
    history.main()


def reread(mocker, command: str, cited: str, **who) -> None:
    run_history(mocker, command, cited, *(["--at", "1"] if command == "--read" else []), **who)


REREADS = ["--show", "--read"]


@pytest.mark.parametrize("command", REREADS)
@pytest.mark.parametrize("email", OUTSIDERS)
def test_the_agent_finds_no_private_conversation_its_person_is_not_a_member_of_even_an_admin(
    mocker, capsys, email, command
):
    conv_id = conversation()
    errors = []

    for cited in (conv_id, new_conv_id()):
        with pytest.raises(SystemExit) as exit_:
            reread(mocker, command, cited, user=email)
        assert exit_.value.code == 1
        out, err = capsys.readouterr()
        assert out == ""
        errors.append(err.replace(cited, "<id>"))

    assert errors[0] == errors[1] == "Error: conversation not found: <id>\n"


@pytest.mark.parametrize("command", REREADS)
def test_the_agent_rereads_a_private_conversation_in_a_private_conversation_its_person_reads_alone(
    mocker, capsys, command
):
    here = conversation(member=None, title="Ici")

    reread(mocker, command, conversation(), user=OWNER, current=here)

    out = capsys.readouterr().out
    assert TITLE in out
    assert SAID in out


@pytest.mark.parametrize(
    "level, member",
    [(access.SHARED, None), (access.OPEN, None), (access.RESTRICTED, MEMBER), (None, None)],
    ids=["shared", "open", "private-with-a-member", "no-current-conversation"],
)
@pytest.mark.parametrize("command", REREADS)
def test_the_agent_does_not_reread_a_private_conversation_where_others_would_read_it(
    mocker, capsys, level, member, command
):
    here = conversation(level, member=member, title="Ici") if level else None

    with pytest.raises(SystemExit) as stopped:
        reread(mocker, command, conversation(), user=OWNER, current=here)

    out, err = capsys.readouterr()
    assert (stopped.value.code, out) == (1, "")
    assert "private conversation" in err and TITLE not in err


def test_the_periodic_tagger_writes_nothing_of_a_conversation_gone_private_while_it_worked(mocker):
    conv_id, other = conversation(access.SHARED), tagged(conversation(access.SHARED), "zibeline")

    def suggested_while_it_goes_private(subject, *_):
        if subject.object_id == conv_id:
            sharing.set_access(conv_id, OWNER, access.RESTRICTED)
        return ["zibeline"]

    mocker.patch.object(tag_suggestions, "suggest_for", side_effect=suggested_while_it_goes_private)

    tag_suggestions.run("conversation", apply=False)

    assert suggestions(conv_id) == []
    assert len(suggestions(other)) == 1


def test_a_job_output_writes_nothing_back_of_a_conversation_gone_private_since_its_export():
    conv_id, shared = conversation(), conversation(access.SHARED)
    rows = f"object_type,object_id,title,tags\nconversation,{conv_id},{TITLE},\nconversation,{shared},{TITLE},\n"

    tag_suggestions.ingest_job_output(rows, apply=False)

    assert suggestions(conv_id) == []
    assert len(suggestions(shared)) == 1


@pytest.mark.parametrize(
    "level, owner, member, found",
    [
        (access.RESTRICTED, OWNER, None, True),
        (access.RESTRICTED, OWNER, MEMBER, False),
        (access.RESTRICTED, OTHER, OWNER, False),
        (access.RESTRICTED, OTHER, None, False),
        (access.SHARED, OWNER, None, False),
        (access.OPEN, OWNER, None, False),
        (None, None, None, False),
    ],
    ids=["private-alone", "private-with-a-member", "private-of-another", "private-of-another-alone"]
    + ["shared", "open", "no-current-conversation"],
)
def test_the_agent_lists_its_persons_private_conversations_only_in_a_conversation_only_they_read(
    mocker, capsys, level, owner, member, found
):
    private, shared = conversation(member=None), conversation(access.SHARED, member=None)
    current = conversation(level, owner=owner, member=member, title="Ici") if level else None

    run_history(mocker, "--search", SAID_WORD, user=OWNER, current=current)

    out = capsys.readouterr().out
    assert f"/c/{shared}" in out
    assert (f"/c/{private}" in out) is found
    assert (TITLE in out.replace(f"/c/{shared}  {TITLE}", "")) is found


@pytest.mark.parametrize(
    "level, owner, member, found",
    [
        (access.RESTRICTED, OWNER, None, True),
        (access.RESTRICTED, OWNER, MEMBER, False),
        (access.RESTRICTED, OTHER, OWNER, False),
        (access.SHARED, OWNER, None, False),
        (access.OPEN, OWNER, None, False),
    ],
    ids=["private-alone", "private-with-a-member", "private-of-another", "shared", "open"],
)
def test_the_prompt_names_its_persons_private_conversations_only_in_a_conversation_only_they_read(
    level, owner, member, found
):
    private, shared = conversation(member=None), conversation(access.SHARED, member=None)
    current = conversation(level, owner=owner, member=member, title="Ici")

    listed = [cid for _, cid, _ in store.list_titles_before(OWNER, current, limit=15)]

    assert shared in listed
    assert (private in listed) is found


# 13. Les copies


@pytest.mark.parametrize("copier", [OWNER, MEMBER, ADMIN, OTHER])
def test_nobody_copies_a_private_conversation(client, copier):
    conv_id = conversation()

    refused = client.post(API.format(conv_id) + "/fork", **signed_in(copier))

    assert refused.status_code == 403
    with get_db() as session:
        assert session.scalars(select(Conversation.id)).all() == [conv_id]


@pytest.mark.parametrize("email, level, offered", [(OWNER, access.RESTRICTED, False), (OWNER, access.SHARED, True)])
def test_the_page_of_a_private_conversation_does_not_offer_to_copy_it(client, email, level, offered):
    text = page(client, f"/c/{conversation(level)}", email)

    assert ('id="forkConvBtn"' in text) is offered


# 14. Le refus


def test_the_refusal_page_of_a_private_conversation_offers_to_ask_for_access_and_says_nothing_of_it(client):
    conv_id = conversation()
    store.update_conversation(conv_id, title="Titre tamanoir")

    refused = client.get(f"/c/{conv_id}", headers=signed_in(OTHER)["headers"] | {"Accept": "text/html"})

    assert refused.status_code == 403
    assert "Vous n'avez pas accès à cette conversation" in refused.text
    assert f'<form method="post" action="/api/conversations/{conv_id}/access-requests">' in refused.text
    for secret in (OWNER, OWNER.split("@")[0], MEMBER, "tamanoir", SAID_WORD):
        assert secret not in refused.text


def test_a_followed_link_to_a_private_conversation_is_sent_to_its_refusal_page(client):
    conv_id = conversation()

    refused = client.get(f"/c/{conv_id}", headers=signed_in(OTHER)["headers"] | {"HX-Boosted": "true"})

    assert refused.status_code == 403
    assert refused.headers["HX-Redirect"] == f"/c/{conv_id}"
    assert "HX-Refresh" not in refused.headers


@pytest.mark.parametrize(
    "method, path, kwargs",
    [
        ("GET", API, {}),
        ("GET", API + "/tags", {}),
        ("PATCH", API, {"json": {"title": "pirate"}}),
        ("POST", API + "/messages", {"json": {"content": "q"}}),
    ],
    ids=["read", "read-tags", "rename", "send"],
)
def test_a_request_refused_on_a_conversation_one_cannot_read_asks_the_page_to_reload(client, method, path, kwargs):
    conv_id = conversation()

    refused = client.request(method, path.format(conv_id), **kwargs, **signed_in(OTHER))

    assert refused.status_code == 403
    assert refused.headers["content-type"] == "application/json"
    assert refused.headers["HX-Refresh"] == "true"
    assert "HX-Redirect" not in refused.headers
    assert TITLE not in refused.text


@pytest.mark.parametrize(
    "method, path, kwargs",
    [
        ("PATCH", API, {"json": {"title": "pirate"}}),
        ("POST", API + "/messages", {"json": {"content": "q"}}),
        ("PUT", API + "/access", {"json": {"access": "open"}}),
    ],
    ids=["rename", "send", "set-level"],
)
def test_a_write_refused_to_a_reader_leaves_their_page_where_it_is(client, method, path, kwargs):
    conv_id = conversation(access.SHARED)

    refused = client.request(method, path.format(conv_id), **kwargs, **signed_in(OTHER))

    assert refused.status_code == 403
    assert "HX-Refresh" not in refused.headers
    assert "HX-Redirect" not in refused.headers


@pytest.mark.parametrize("email, told", [(OWNER, True), (MEMBER, True), (ADMIN, True), (OTHER, False)])
def test_whether_a_turn_runs_in_a_private_conversation_is_told_to_who_reads_it_only(client, email, told):
    conv_id = conversation()
    store.start_turn(conv_id, "Question", OWNER)

    state = client.get(API.format(conv_id) + "/turn", **signed_in(email))

    assert (state.status_code, "running" in state.json(), "question" in state.json()) == (
        (200, True, True) if told else (403, False, False)
    )


def test_the_waiting_turn_of_a_member_removed_from_a_private_conversation_is_not_played():
    conv_id = conversation()
    store.start_turn(conv_id, "Question", OWNER)
    store.queue_message(conv_id, "Question du membre", MEMBER)
    following = store.close_turn(conv_id, CLEAN).next
    sharing.remove_member(conv_id, OWNER, MEMBER)

    taken = store.take_turn("worker")

    assert (taken.id, taken.user, taken.refused) == (following.id, MEMBER, True)


def test_a_member_removed_from_a_private_conversation_no_longer_learns_whether_a_turn_runs(client):
    conv_id = conversation()
    store.start_turn(conv_id, "Question", OWNER)
    assert client.get(API.format(conv_id) + "/turn", **signed_in(MEMBER)).json()["running"]

    sharing.remove_member(conv_id, OWNER, MEMBER)

    state = client.get(API.format(conv_id) + "/turn", **signed_in(MEMBER))
    assert (state.status_code, state.headers.get("HX-Refresh"), sorted(state.json())) == (403, "true", ["error"])


def test_a_page_refused_to_a_reader_does_not_offer_to_ask_for_access(client):
    conv_id = conversation(access.SHARED)

    refused = client.delete(API.format(conv_id), headers=signed_in(OTHER)["headers"] | {"Accept": "text/html"})

    assert refused.status_code == 403
    assert "access-requests" not in refused.text


# 15. Un admin dans la conversation privée d'une autre personne


def test_an_admin_offered_to_relaunch_the_stuck_private_conversation_of_another_is_told_in_what_capacity(client):
    text = page(client, f"/c/{conversation()}", ADMIN)

    assert 'id="relaunchBtn"' in text
    assert "Lecture en tant qu'admin." in text
    assert 'id="chatInput"' not in text


def test_an_admin_reads_the_private_conversation_of_another_and_is_told_in_what_capacity(client):
    conv_id = conversation()
    # Why: sans réponse, la conversation est en panne et l'admin se voit proposer de la relancer à la place.
    store.add_message(conv_id, "assistant", "Réponse")

    text = page(client, f"/c/{conv_id}", ADMIN)

    assert "Lecture en tant qu'admin." in text
    assert 'id="chatInput"' not in text
    assert SAID in text


@pytest.mark.parametrize(
    "email, level", [(OWNER, access.RESTRICTED), (MEMBER, access.RESTRICTED), (ADMIN, access.SHARED)]
)
def test_whoever_is_not_an_admin_reading_a_private_conversation_is_not_told_so(client, email, level):
    text = page(client, f"/c/{conversation(level)}", email)

    assert "Lecture en tant qu'admin." not in text
    assert ('id="chatInput"' in text) is (email != ADMIN)


@pytest.mark.parametrize(
    "method, path, kwargs",
    [
        ("PUT", API + "/access", {"json": {"access": "open"}}),
        ("POST", API + "/members", {"data": {"email": ADMIN}}),
        ("DELETE", API + "/members/" + MEMBER, {}),
        ("POST", API + "/messages", {"json": {"content": "q"}}),
        ("PATCH", API, {"json": {"title": "pirate"}}),
    ],
    ids=["set-level", "invite", "uninvite", "send", "rename"],
)
def test_an_admin_changes_nothing_of_the_private_conversation_of_another(client, method, path, kwargs):
    conv_id = conversation()

    refused = client.request(method, path.format(conv_id), **kwargs, **signed_in(ADMIN))

    assert refused.status_code == 403
    assert "HX-Refresh" not in refused.headers
    conv = store.get_conversation(conv_id)
    assert (conv.access, conv.members, conv.title, len(conv.messages)) == (access.RESTRICTED, [MEMBER], TITLE, 2)


# 16. Le réglage


@pytest.mark.parametrize("email, status", [(OWNER, 200), (MEMBER, 403), (ADMIN, 403), (OTHER, 403)])
def test_only_its_owner_makes_a_conversation_private(client, email, status):
    conv_id = conversation(access.SHARED)

    r = client.put(API.format(conv_id) + "/access", json={"access": access.RESTRICTED}, **signed_in(email))

    assert r.status_code == status
    assert store.get_conversation(conv_id).access == (access.RESTRICTED if status == 200 else access.SHARED)


@pytest.mark.parametrize("level", sharing.LEVELS)
@pytest.mark.parametrize("email", [OWNER, MEMBER])
def test_the_panel_offers_the_three_levels_and_only_its_owner_can_choose(client, level, email):
    panel = page(client, API.format(conversation(level)) + "/sharing", email)

    for offered in sharing.LEVELS:
        checked = " checked" if offered == level else ""
        assert f'<input type="radio" name="access" value="{offered}"{checked}\n' in panel
    assert ('<fieldset class="conv-share-levels" disabled>' in panel) is (email == MEMBER)
    assert ('<fieldset class="conv-share-levels">' in panel) is (email == OWNER)
