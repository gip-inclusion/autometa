"""Recherche de conversations et de rapports par mots."""

import json

import pytest
from sqlalchemy import event, text, true
from sqlalchemy.exc import OperationalError

from web.database import store
from web.db import get_db, get_engine
from web.models import Message, Tag
from web.stores.tags import TagsMixin

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ALICE = "alice@example.com"
BOB = "bob@example.com"


def headers(email=ALICE):
    return {"X-Forwarded-Email": email}


def make_tag(name, facet, label=None):
    with get_db() as session:
        session.add(Tag(name=name, type=facet, label=label or name, active=True))


def conversation(content, title="Sujet", user_id=ALICE):
    conv = store.create_conversation(user_id=user_id)
    store.update_conversation(conv.id, title=title)
    store.add_message(conv.id, "user", content)
    return conv


def search(client, q, extra=None):
    return client.get("/conversations", params={"q": q, **(extra or {})}, headers=headers()).text


@pytest.mark.parametrize(
    ("q", "trouvee"),
    [
        ("pass", True),
        ("pass candidats", True),
        ("candidats pass", True),
        ("pass employeurs", False),
        ("50", True),
        # Why: la ponctuation sépare les mots : « 50% » cherche « 50 », et « IAE_des » cherche « iae » (« des » est vide).
        ("50%", True),
        ("IAE_des", True),
        ("introuvable", False),
    ],
)
def test_la_recherche_par_mots(client, q, trouvee):
    conv = conversation("les pass IAE des candidats, 50 points")

    assert (f"conv-{conv.id}" in search(client, q)) is trouvee


def test_les_mots_peuvent_venir_du_titre_et_des_messages(client):
    conv = conversation("les candidats", title="Pass IAE")

    assert f"conv-{conv.id}" in search(client, "pass candidats")


def test_une_conversation_aux_nombreux_messages_ne_masque_pas_les_autres(client):
    ancienne = conversation("parlons du pass IAE")
    bavarde = conversation("le pass")
    for _ in range(120):
        store.add_message(bavarde.id, "assistant", "encore le pass")

    html = search(client, "pass")

    assert f"conv-{bavarde.id}" in html
    assert f"conv-{ancienne.id}" in html


def test_les_sorties_d_outils_ne_sont_pas_fouillees(client):
    conv = conversation("combien de candidats ?")
    store.add_message(conv.id, "tool_result", '{"rows": [["zorglub", 12]]}')
    store.add_message(conv.id, "assistant", "Douze candidats en mars")

    assert f"conv-{conv.id}" in search(client, "douze")
    assert f"conv-{conv.id}" not in search(client, "zorglub")


def test_la_recherche_dans_les_echanges_passe_par_l_index_plein_texte():
    executed = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        executed.append((statement, parameters))

    event.listen(get_engine(), "before_cursor_execute", capture)
    try:
        store.search_conversation_ids_by_keyword("candidats", true())
    finally:
        event.remove(get_engine(), "before_cursor_execute", capture)
    statement, parameters = executed[-1]

    index = next(i for i in Message.__table__.indexes if i.name == "idx_messages_fts")
    with get_db() as session:
        # Why: `create_all` n'ajoute pas un index à une table déjà créée par une version antérieure.
        index.create(session.connection(), checkfirst=True)
        # Why: sur une table de test presque vide le planificateur préfère la lecture complète ;
        # l'écarter montre si l'index partiel est utilisable par la requête, pas s'il est rentable.
        session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = session.connection().exec_driver_sql(f"EXPLAIN {statement}", parameters).scalars().all()

    assert "idx_messages_fts" in "\n".join(plan)


@pytest.mark.parametrize(("q", "trouvee"), [("julien", True), ("DUPONT pass", True), ("gouv", False)])
def test_la_recherche_par_auteur_ignore_le_domaine_commun(client, q, trouvee):
    conv = conversation("les pass IAE", user_id="julien.dupont@inclusion.gouv.fr")

    assert (f"conv-{conv.id}" in search(client, q)) is trouvee


def test_la_recherche_et_les_filtres_se_combinent(client):
    make_tag("appli", "feature", "Application")
    avec_tag = conversation("les pass IAE")
    store.set_conversation_tags(avec_tag.id, ["appli"])
    sans_tag = conversation("les pass IAE aussi")

    html = search(client, "pass", {"tag": "appli"})

    assert f"conv-{avec_tag.id}" in html
    assert f"conv-{sans_tag.id}" not in html


@pytest.mark.parametrize(
    ("params", "visible", "cachee"), [({"show": "mine"}, ALICE, BOB), ({"author": BOB}, BOB, ALICE)]
)
def test_la_recherche_respecte_mes_conversations_et_le_filtre_createur(client, params, visible, cachee):
    convs = {user: conversation("les pass IAE", user_id=user) for user in (ALICE, BOB)}

    html = search(client, "pass", params)

    assert f"conv-{convs[visible].id}" in html
    assert f"conv-{convs[cachee].id}" not in html


def test_recherche_vide_liste_complete(client):
    conv = conversation("peu importe")

    assert f"conv-{conv.id}" in client.get("/conversations", headers=headers()).text


@pytest.mark.parametrize(
    ("q", "trouve"), [("pass", True), ("pass rapport", True), ("pass convention", False), ("100%", False)]
)
def test_la_recherche_de_rapports_par_mots(client, q, trouve):
    rapport = store.create_report(title="Rapport pass IAE 100 jours", content="x", user_id=ALICE)

    assert (rapport.title in search(client, q)) is trouve


def test_un_rapport_hors_des_cent_plus_recents_reste_trouvable(client):
    ancien = store.create_report(title="Rapport zorglub", content="x", user_id=ALICE)
    for i in range(101):
        store.create_report(title=f"Autre {i}", content="x", user_id=ALICE)

    assert ancien.title in search(client, "zorglub")


def test_la_recherche_trouve_le_fil_slack_d_une_conversation():
    conv = store.create_conversation(user_id="camille@inclusion.gouv.fr", slack_thread=("C0SEARCH", "1700000000.5"))
    store.add_message(conv.id, "user", "Une question")
    fil = {"messages": [{"author": "Louis", "at": "22/11 14:05", "text": "un motrarissime du fil"}]}
    store.add_message(conv.id, "slack_context", json.dumps(fil, ensure_ascii=False))
    store.add_message(conv.id, "tool_result", "motrarissime dans une sortie d'outil")

    assert conv.id in store.search_conversation_ids_by_keyword("motrarissime", true())
    autre = store.create_conversation(user_id="camille@inclusion.gouv.fr")
    store.add_message(autre.id, "tool_result", "motrarissime dans une sortie d'outil")
    assert autre.id not in store.search_conversation_ids_by_keyword("motrarissime", true())


def cancelled_query():
    """The error Postgres raises when the statement timeout cancels a query."""
    with get_db() as session:
        session.execute(text("SET LOCAL statement_timeout = '10ms'"))
        try:
            session.execute(text("SELECT pg_sleep(1)"))
        except OperationalError as error:
            return error
    raise AssertionError("pg_sleep was not cancelled")


def test_une_recherche_trop_longue_est_interrompue_et_la_page_le_dit(client, mocker):
    error = cancelled_query()
    mocker.patch.object(TagsMixin, "search_conversation_ids_by_keyword", side_effect=error)

    answer = client.get("/conversations", params={"q": "pass"}, headers=headers())

    assert answer.status_code == 200
    assert "a pris trop de temps et a été interrompue" in answer.text


def test_une_autre_erreur_de_la_base_pendant_la_recherche_remonte(client, mocker):
    error = OperationalError("SELECT", {}, mocker.Mock(pgcode="08006"))
    mocker.patch.object(TagsMixin, "search_conversation_ids_by_keyword", side_effect=error)

    with pytest.raises(OperationalError):
        client.get("/conversations", params={"q": "pass"}, headers=headers())


def test_la_recherche_dans_les_echanges_est_bornee_dans_le_temps():
    executed = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        executed.append(statement.lower())

    event.listen(get_engine(), "before_cursor_execute", capture)
    try:
        store.search_conversation_ids_by_keyword("candidats", true())
    finally:
        event.remove(get_engine(), "before_cursor_execute", capture)

    assert any("statement_timeout" in statement for statement in executed[:-1])


@pytest.mark.parametrize(
    ("q", "trouvee"),
    [
        ("candidat", True),
        ("le candidat", True),
        ("andida", False),
    ],
)
def test_les_echanges_se_cherchent_par_mots_francais(client, q, trouvee):
    conv = conversation("Combien de candidatures acceptées ?", title="Sujet")
    store.add_message(conv.id, "assistant", "Trois candidats retenus")

    assert (f"conv-{conv.id}" in search(client, q)) is trouvee


@pytest.mark.parametrize(("q", "trouvee"), [("été", True), ("pas", False)])
def test_une_recherche_faite_seulement_de_mots_vides_les_cherche_en_sous_chaine(client, q, trouvee):
    conv = conversation("Les candidatures de l'été", title="Sujet")

    assert (f"conv-{conv.id}" in search(client, q)) is trouvee


@pytest.mark.parametrize("q", ["50%", "IAE_des"])
def test_les_jokers_ne_jouent_pas_dans_le_titre(client, q):
    conv = conversation("rien à voir", title="Les pass IAE des candidats, 50 points")

    assert f"conv-{conv.id}" not in search(client, q)


def test_un_fragment_du_titre_se_trouve_encore(client):
    conv = conversation("rien à voir", title="Pilotage des candidatures")

    assert f"conv-{conv.id}" in search(client, "andida")


def test_un_mot_apres_un_retour_a_la_ligne_d_un_fil_slack_se_trouve(client):
    conv = conversation("une question")
    thread = json.dumps({"messages": [{"author": "Camille", "text": "Bonjour\ncandidats retenus\n\ntransmis hier"}]})
    store.add_message(conv.id, "slack_context", thread)

    assert f"conv-{conv.id}" in search(client, "candidats")
    assert f"conv-{conv.id}" in search(client, "transmis")


def test_une_barre_oblique_inverse_dans_une_reponse_reste_du_texte(client):
    conv = conversation("une question")
    store.add_message(conv.id, "assistant", r"Le fichier est dans C:\temp\rapports\nadia, et a \neq b.")

    assert f"conv-{conv.id}" in search(client, "nadia")
    assert f"conv-{conv.id}" in search(client, "rapports")


@pytest.mark.parametrize(
    ("q", "trouvee"),
    [
        ("candi", True),
        ("candidat", True),
        ("accep", True),
        ("ins", True),
        ("gén", True),
        ("123456789", True),
        ("julien", True),
        ("ca", False),
        ("dupont", False),
        ("metabase", False),
    ],
)
def test_un_mot_vaut_pour_son_debut_des_trois_caracteres(client, q, trouvee):
    conv = conversation("Combien de candidatures acceptées ?", title="Sujet")
    store.add_message(
        conv.id,
        "assistant",
        "SIRET 12345678901234, écrire à julien.dupont@inclusion.gouv.fr, voir /var/data/metabase. Insertion, "
        "généralement.",
    )

    assert (f"conv-{conv.id}" in search(client, q)) is trouvee
