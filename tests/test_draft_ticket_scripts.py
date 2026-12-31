import argparse
import json
import subprocess
import sys
from argparse import Namespace
from importlib import import_module
from pathlib import Path

import httpx
import pytest

from lib import backlog, backlog_templates, notion
from lib.figma import Frame
from skills.draft_ticket.scripts import author, common, context, create, duplicates, mockup, template

CONTEXT = {
    "generated_at": "2026-10-30T02:00:00+00:00",
    "statuses": ["Cadrage"],
    "types": ["Fonctionnalité"],
    "squads": ["Inclusion"],
    "labels": ["Urgent"],
    "data_source_id": "ds",
    "templates": [{"id": "11111111-2222-3333-4444-555555555555", "name": "Ticket PM"}],
    "teams": [
        {
            "id": "e1",
            "name": "Emplois inclusifs et dispositifs réglementés",
            "epics": [{"id": "p1", "name": "RUN EMPLOIS"}],
            "recent_titles": [],
        },
    ],
}
AUTHOR = backlog.Author(name="Camille", roles=["Responsable d'équipe"], teams=["e1"], notion_id="u1")


def draft(tmp_path, **fields):
    values = {
        "title": "Masquer les candidatures anciennes",
        "body": ":autometa: Texte.",
        "teams": ["Emplois inclusifs et dispositifs réglementés"],
        "status": "Cadrage",
        "types": ["Fonctionnalité"],
        "epic": "RUN EMPLOIS",
    }
    values.update(fields)
    path = tmp_path / "draft.json"
    path.write_text(json.dumps(values, ensure_ascii=False))
    return str(path)


def setup_create(mocker):
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(common.config, "NOTION_ANNUAIRE_DB", "directory")
    mocker.patch.object(create.backlog_storage, "current_context", return_value=CONTEXT)
    mocker.patch.object(create.config, "agent_user_email", return_value="camille@exemple.fr")
    mocker.patch.object(create.backlog, "find_author", return_value=AUTHOR)
    mocker.patch.object(
        create.backlog,
        "backlog_schema",
        return_value={
            "statuses": ["Cadrage"],
            "types": ["Fonctionnalité"],
            "columns": {"Epic - feuille de route": "relation", "POM": "people"},
        },
    )
    mocker.patch.object(create.backlog_creation, "check_relations")
    mocker.patch.object(create.backlog_creation, "autometa_emoji", return_value="emoji-1")
    mocker.patch("lib.notion.query_database", return_value=[])
    creation = mocker.patch.object(create.backlog_creation, "create_ticket", return_value=("p", "https://notion/p"))
    return create, creation


def test_resolve_passes_squads_labels_and_doc_update_to_the_ticket():
    values = {"title": "T", "body": "B", "teams": ["Emplois inclusifs et dispositifs réglementés"]}
    values |= {"status": "Cadrage", "types": ["Fonctionnalité"]}
    ticket = create.resolve(
        {**values, "squads": ["Inclusion"], "labels": ["Urgent"], "doc_update": True}, CONTEXT, None
    )
    assert (ticket.squads, ticket.labels, ticket.doc_update) == (["Inclusion"], ["Urgent"], True)
    bare = create.resolve(values, CONTEXT, None)
    assert (bare.squads, bare.labels, bare.doc_update) == (None, None, False)
    emptied = create.resolve({**values, "squads": [], "labels": []}, CONTEXT, None)
    assert (emptied.squads, emptied.labels) == ([], [])


def test_dod_5_create_without_go_creates_nothing(mocker, tmp_path):
    create, creation = setup_create(mocker)
    output = create.run(Namespace(draft=draft(tmp_path), go=False))
    creation.assert_not_called()
    create.backlog_creation.check_relations.assert_called_once()
    assert output.startswith("Vérification seulement")
    assert '"POM"' in output
    assert "Corps : 1 blocs" in output
    assert "Texte." in output


def test_dod_5_create_without_go_goes_through_prepare(mocker, tmp_path):
    create, creation = setup_create(mocker)
    prepare = mocker.spy(create.backlog_creation, "prepare")
    create.run(Namespace(draft=draft(tmp_path), go=False))
    prepare.assert_called_once()
    creation.assert_not_called()


def test_dod_5_create_with_go_resolves_names_and_author(mocker, tmp_path):
    create, creation = setup_create(mocker)
    assert create.run(Namespace(draft=draft(tmp_path), go=True)) == "Ticket créé : https://notion/p"
    ticket = creation.call_args.args[0]
    assert (ticket.teams, ticket.epic, ticket.author_field, ticket.author_notion_id) == (["e1"], "p1", "POM", "u1")
    assert ticket.names == {"e1": "Emplois inclusifs et dispositifs réglementés", "p1": "RUN EMPLOIS"}


def test_create_keeps_the_field_given_by_the_author(mocker, tmp_path):
    create, creation = setup_create(mocker)
    create.run(Namespace(draft=draft(tmp_path, author_field="UX"), go=True))
    assert creation.call_args.args[0].author_field == "UX"


@pytest.mark.parametrize(
    ("fields", "message"),
    [({"teams": ["Équipe fantôme"]}, "Équipe inconnue"), ({"epic": "Épic fantôme"}, "Épic inconnu")],
)
def test_create_refuses_an_unknown_name(mocker, tmp_path, fields, message):
    create, creation = setup_create(mocker)
    with pytest.raises(ValueError, match=message):
        create.run(Namespace(draft=draft(tmp_path, **fields), go=True))
    creation.assert_not_called()


@pytest.mark.parametrize(
    ("url", "prefix"),
    [
        ("https://exemple.fr/x", "Ce n'est pas un lien Figma"),
        ("https://www.figma.com/board/AAAAAAAAAAAAAAAAAAAAAA/x", "Lien Figma sans cadre précis"),
    ],
)
def test_dod_1_mockup_does_not_read_an_unusable_link(mocker, url, prefix):
    mocker.patch.object(mockup.config, "FIGMA_ACCESS_TOKEN", "jeton")
    mocker.patch.object(mockup.config, "agent_conversation_id", return_value="conv-1")
    read = mocker.patch.object(mockup.figma, "read_frames")
    assert mockup.run(Namespace(url=url)).startswith(prefix)
    read.assert_not_called()


def test_dod_1_mockup_lists_frames_texts_and_images(mocker, tmp_path):
    mocker.patch.object(mockup.config, "FIGMA_ACCESS_TOKEN", "jeton")
    mocker.patch.object(mockup.config, "agent_conversation_id", return_value="conv-1")
    mocker.patch.object(mockup, "conversation_folder", return_value=tmp_path)
    mocker.patch.object(
        mockup.figma, "read_frames", return_value=[Frame(id="2:2", name="Choix 1", texts=["Accepter"], width=100)]
    )
    mocker.patch.object(mockup.figma, "export_images", return_value={"2:2": tmp_path / "frame-1.png"})
    output = mockup.run(Namespace(url="https://www.figma.com/design/AAAAAAAAAAAAAAAAAAAAAA/x?node-id=1-2"))
    assert "## Cadre 1 : Choix 1" in output
    assert f"Image à regarder : {tmp_path / 'frame-1.png'}" in output
    assert "- Accepter" in output


FRAME_LINK = "https://www.figma.com/design/AAAAAAAAAAAAAAAAAAAAAA/x?node-id=1-2"
REQUEST = httpx.Request("GET", "https://api.figma.com")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            httpx.HTTPStatusError("403", request=REQUEST, response=httpx.Response(403)),
            "Maquette non lue : Figma répond 403 (fichier non partagé avec le jeton, ou jeton expiré).",
        ),
        (
            httpx.HTTPStatusError("404", request=REQUEST, response=httpx.Response(404)),
            "Maquette non lue : Figma répond 404 (fichier introuvable).",
        ),
        (
            httpx.HTTPStatusError("429", request=REQUEST, response=httpx.Response(429)),
            "Maquette non lue : Figma limite les appels (429), réessayer dans une minute.",
        ),
        (httpx.ConnectTimeout("lent", request=REQUEST), "Maquette non lue : Figma ne répond pas."),
    ],
)
def test_dod_1_mockup_says_why_it_is_not_read(mocker, error, expected):
    mocker.patch.object(mockup.config, "FIGMA_ACCESS_TOKEN", "jeton")
    mocker.patch.object(mockup.config, "agent_conversation_id", return_value="conv-1")
    mocker.patch.object(mockup.figma, "read_frames", side_effect=error)
    assert mockup.run(Namespace(url=FRAME_LINK)) == expected


def test_dod_1_mockup_reports_a_missing_frame(mocker):
    mocker.patch.object(mockup.config, "FIGMA_ACCESS_TOKEN", "jeton")
    mocker.patch.object(mockup.config, "agent_conversation_id", return_value="conv-1")
    mocker.patch.object(mockup.figma, "read_frames", return_value=[])
    assert mockup.run(Namespace(url=FRAME_LINK)).startswith("Cadre introuvable dans ce fichier Figma")


def test_dod_1_mockup_keeps_the_texts_when_images_fail(mocker):
    mocker.patch.object(mockup.config, "FIGMA_ACCESS_TOKEN", "jeton")
    mocker.patch.object(mockup.config, "agent_conversation_id", return_value="conv-1")
    mocker.patch.object(
        mockup.figma, "read_frames", return_value=[Frame(id="2:2", name="Choix 1", texts=["Accepter"], width=100)]
    )
    mocker.patch.object(mockup.figma, "export_images", side_effect=httpx.ReadTimeout("lent", request=REQUEST))
    output = mockup.run(Namespace(url=FRAME_LINK))
    assert "Images non rendues (Maquette non lue : Figma ne répond pas.) : se fier aux textes." in output
    assert "- Accepter" in output
    assert "Image à regarder" not in output


def test_author_without_session_says_so(mocker):
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(common.config, "NOTION_ANNUAIRE_DB", "directory")
    mocker.patch.object(author.config, "agent_user_email", return_value=None)
    assert author.run(Namespace(team=[])) == "Personne connectée inconnue : l'auteur ne sera pas inscrit."


def test_dod_3_author_gives_the_field_for_the_target_team(mocker):
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(common.config, "NOTION_ANNUAIRE_DB", "directory")
    mocker.patch.object(author.config, "agent_user_email", return_value="camille@exemple.fr")
    mocker.patch.object(author.backlog, "find_author", return_value=AUTHOR)
    mocker.patch.object(author.backlog_storage, "current_context", return_value=CONTEXT)
    output = author.run(Namespace(team=["Emplois inclusifs et dispositifs réglementés"]))
    assert "Rôles : Responsable d'équipe" in output
    assert "Inscrit dans : POM" in output


def test_context_refresh_reads_notion_and_stores(mocker):
    script = context
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(script.backlog, "load_context", return_value=CONTEXT)
    store = mocker.patch.object(script.backlog_storage, "save_context")
    output = script.run(Namespace(refresh=True))
    store.assert_called_once_with(CONTEXT)
    assert "## Emplois inclusifs et dispositifs réglementés" in output


def test_dod_3_duplicates_lists_similar_tickets(mocker):
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(
        duplicates.backlog,
        "find_duplicates",
        return_value=[{"title": "T", "url": "u", "status": "Cadrage", "shared": 3}],
    )
    assert duplicates.run(Namespace(title="Masquer les candidatures")) == "- T (Cadrage, 3 mots communs) u"


def call_main(mocker, script, *arguments):
    mocker.patch("sys.argv", [f"{script.__name__}.py", *arguments])
    script.main()


def test_create_without_argument_reads_and_consumes_the_conversation_draft(mocker, tmp_path):
    create, creation = setup_create(mocker)
    path = tmp_path / "ticket-draft.json"
    path.write_text(Path(draft(tmp_path)).read_text())
    mocker.patch.object(create, "conversation_folder", return_value=tmp_path)
    assert create.run(Namespace(draft=None, go=True)).startswith("Ticket créé")
    assert not path.exists()
    creation.assert_called_once()


def test_create_without_argument_or_conversation_refuses(mocker):
    create, creation = setup_create(mocker)
    mocker.patch.object(common.config, "agent_conversation_id", return_value=None)
    with pytest.raises(ValueError, match="AUTOMETA_CONVERSATION_ID absent"):
        create.run(Namespace(draft=None, go=True))
    creation.assert_not_called()


def test_conversation_folder_is_the_conversation_folder_under_the_workdir_root(mocker, tmp_path):
    mocker.patch.object(common.config, "agent_conversation_id", return_value="conv-1")
    mocker.patch.object(common.config, "WORKDIR_ROOT", tmp_path)
    assert common.conversation_folder() == tmp_path / "conv-1"


def test_create_deletes_the_draft_after_creation(mocker, tmp_path):
    create, _ = setup_create(mocker)
    path = draft(tmp_path)
    create.run(Namespace(draft=path, go=True))
    assert not Path(path).exists()


@pytest.mark.parametrize("field", ["title", "body", "teams", "status", "types"])
def test_create_refuses_a_draft_without_a_required_field(mocker, tmp_path, field):
    create, creation = setup_create(mocker)
    with pytest.raises(ValueError, match=field):
        create.run(Namespace(draft=draft(tmp_path, **{field: None}), go=True))
    creation.assert_not_called()


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"teams": "Emplois"}, "Le champ teams du brouillon doit être une liste de textes"),
        ({"squads": "Inclusion"}, "Le champ squads du brouillon doit être une liste de textes"),
        ({"labels": [1]}, "Le champ labels du brouillon doit être une liste de textes"),
        ({"labels": None}, "Le champ labels du brouillon doit être une liste de textes"),
        ({"doc_update": "oui"}, "Le champ doc_update du brouillon doit être true ou false"),
    ],
)
def test_create_refuses_fields_of_the_wrong_type(mocker, tmp_path, fields, message):
    create, creation = setup_create(mocker)
    with pytest.raises(ValueError, match=message):
        create.run(Namespace(draft=draft(tmp_path, **fields), go=True))
    creation.assert_not_called()


def test_create_without_backlog_database_refuses(mocker, tmp_path):
    create, creation = setup_create(mocker)
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", None)
    with pytest.raises(ValueError, match="NOTION_BACKLOG_DB absent"):
        create.run(Namespace(draft=draft(tmp_path), go=True))
    creation.assert_not_called()


def test_create_goes_on_without_author_when_the_directory_is_unreadable(mocker, tmp_path):
    create, creation = setup_create(mocker)
    mocker.patch.object(create.backlog, "find_author", side_effect=httpx.ReadTimeout("lent", request=REQUEST))
    output = create.run(Namespace(draft=draft(tmp_path), go=True))
    assert "Ticket créé : https://notion/p" in output
    assert "Auteur non inscrit : annuaire ou comptes Notion illisibles." in output
    assert creation.call_args.args[0].author_field is None


@pytest.mark.parametrize("go", [False, True])
def test_create_does_not_look_the_author_up_without_the_directory(mocker, tmp_path, go):
    create, _ = setup_create(mocker)
    mocker.patch.object(common.config, "NOTION_ANNUAIRE_DB", None)
    find_author = mocker.patch.object(create.backlog, "find_author")
    output = create.run(Namespace(draft=draft(tmp_path), go=go))
    find_author.assert_not_called()
    assert "Auteur non inscrit : NOTION_ANNUAIRE_DB absent." in output
    assert "pas de compte Notion" not in output


def test_create_without_known_author_still_creates(mocker, tmp_path):
    create, creation = setup_create(mocker)
    mocker.patch.object(create.backlog, "find_author", return_value=None)
    create.run(Namespace(draft=draft(tmp_path), go=True))
    assert creation.call_args.args[0].author_notion_id is None


def test_dod_5_create_dry_run_shows_the_resolved_names(mocker, tmp_path):
    create, _ = setup_create(mocker)
    output = create.run(Namespace(draft=draft(tmp_path), go=False))
    assert '"p1": "RUN EMPLOIS"' in output


def test_dod_5_create_cli_without_go_creates_nothing(mocker, tmp_path, capsys):
    create, creation = setup_create(mocker)
    call_main(mocker, create, draft(tmp_path))
    creation.assert_not_called()
    assert capsys.readouterr().out.startswith("Vérification seulement")


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            httpx.HTTPStatusError("404", request=REQUEST, response=httpx.Response(404, text="object_not_found")),
            "Notion répond 404 : object_not_found",
        ),
        (httpx.ConnectTimeout("lent", request=REQUEST), "Notion ne répond pas : vérifier dans Notion"),
    ],
)
def test_create_cli_reports_the_notion_error(mocker, tmp_path, error, message):
    create, creation = setup_create(mocker)
    creation.side_effect = error
    path = draft(tmp_path)
    with pytest.raises(SystemExit, match=message):
        call_main(mocker, create, path, "--go")
    assert Path(path).exists()


def test_create_cli_refuses_a_missing_file(mocker, tmp_path):
    create, _ = setup_create(mocker)
    with pytest.raises(SystemExit, match="Refusé, rien n'est créé"):
        call_main(mocker, create, str(tmp_path / "absent.json"))


def test_create_cli_refuses_invalid_json(mocker, tmp_path):
    create, _ = setup_create(mocker)
    invalid_file = tmp_path / "mauvais.json"
    invalid_file.write_text("{pas du json")
    with pytest.raises(SystemExit, match="Refusé, rien n'est créé"):
        call_main(mocker, create, str(invalid_file))


def test_create_cli_refuses_an_unknown_team(mocker, tmp_path):
    create, _ = setup_create(mocker)
    with pytest.raises(SystemExit, match="Équipe inconnue"):
        call_main(mocker, create, draft(tmp_path, teams=["Équipe fantôme"]))


@pytest.mark.parametrize("name", ["context", "duplicates", "author", "template"])
def test_read_scripts_without_backlog_database_say_so(mocker, name):
    script = import_module(f"skills.draft_ticket.scripts.{name}")
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", None)
    output = script.run(Namespace(refresh=False, title="x", team=[], link=None))
    assert output.startswith("NOTION_BACKLOG_DB absent")


def test_duplicates_without_result(mocker):
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(duplicates.backlog, "find_duplicates", return_value=[])
    assert duplicates.run(Namespace(title="x")) == "Aucun ticket proche."


def test_context_without_refresh_reads_the_stored_context(mocker):
    script = context
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(script.backlog_storage, "current_context", return_value=CONTEXT)
    payload = mocker.patch.object(script.backlog, "load_context")
    assert "## Emplois inclusifs et dispositifs réglementés" in script.run(Namespace(refresh=False))
    payload.assert_not_called()


def test_author_not_found_says_so(mocker):
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(common.config, "NOTION_ANNUAIRE_DB", "directory")
    mocker.patch.object(author.config, "agent_user_email", return_value="x@exemple.fr")
    mocker.patch.object(author.backlog, "find_author", return_value=None)
    assert author.run(Namespace(team=[])).startswith("Absent de l'Annuaire")


def test_author_reports_an_unknown_team(mocker):
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(common.config, "NOTION_ANNUAIRE_DB", "directory")
    mocker.patch.object(author.config, "agent_user_email", return_value="camille@exemple.fr")
    mocker.patch.object(author.backlog, "find_author", return_value=AUTHOR)
    mocker.patch.object(author.backlog_storage, "current_context", return_value=CONTEXT)
    field = mocker.patch.object(author.backlog, "author_field", return_value="POM")
    output = author.run(Namespace(team=["Équipe fantôme", "Emplois inclusifs et dispositifs réglementés"]))
    assert "Équipe inconnue : Équipe fantôme (nom exact : voir context.py)" in output
    field.assert_called_once_with(AUTHOR, ["e1"])


def test_dod_1_mockup_without_figma_token_says_so(mocker):
    mocker.patch.object(mockup.config, "FIGMA_ACCESS_TOKEN", None)
    read = mocker.patch.object(mockup.figma, "read_frames")
    assert mockup.run(Namespace(url=FRAME_LINK)).startswith("FIGMA_ACCESS_TOKEN absent")
    read.assert_not_called()


def test_dod_1_mockup_does_not_claim_access_denied_on_a_500(mocker):
    mocker.patch.object(mockup.config, "FIGMA_ACCESS_TOKEN", "jeton")
    mocker.patch.object(mockup.config, "agent_conversation_id", return_value="conv-1")
    error = httpx.HTTPStatusError("500", request=REQUEST, response=httpx.Response(500))
    mocker.patch.object(mockup.figma, "read_frames", side_effect=error)
    assert mockup.run(Namespace(url=FRAME_LINK)) == "Maquette non lue : Figma répond 500."


def test_dod_1_mockup_reports_frames_without_text_or_image(mocker, tmp_path):
    mocker.patch.object(mockup.config, "FIGMA_ACCESS_TOKEN", "jeton")
    mocker.patch.object(mockup.config, "agent_conversation_id", return_value="conv-1")
    mocker.patch.object(mockup, "conversation_folder", return_value=tmp_path)
    frames = [
        Frame(id="2:2", name="Vide", texts=[], width=100),
        Frame(id="2:3", name="Autre", texts=["Ok"], width=100),
    ]
    mocker.patch.object(mockup.figma, "read_frames", return_value=frames)
    mocker.patch.object(mockup.figma, "export_images", return_value={"2:3": tmp_path / "c.png"})
    output = mockup.run(Namespace(url=FRAME_LINK))
    assert "Textes visibles : aucun" in output
    assert "Image non rendue" in output


def test_create_does_not_fail_when_the_draft_is_already_gone(mocker, tmp_path):
    create, creation = setup_create(mocker)
    path = Path(draft(tmp_path))
    creation.side_effect = lambda ticket: (path.unlink(), ("p", "https://notion/p"))[1]
    assert create.run(Namespace(draft=str(path), go=True)).startswith("Ticket créé")


def test_create_cli_treats_a_5xx_as_no_answer(mocker, tmp_path):
    create, creation = setup_create(mocker)
    creation.side_effect = httpx.HTTPStatusError(
        "502", request=REQUEST, response=httpx.Response(502, text="bad gateway")
    )
    with pytest.raises(SystemExit, match="Notion ne répond pas correctement : vérifier dans Notion"):
        call_main(mocker, create, draft(tmp_path), "--go")


def test_create_refuses_a_draft_that_is_not_an_object(mocker, tmp_path):
    create, _ = setup_create(mocker)
    array_file = tmp_path / "liste.json"
    array_file.write_text("[1, 2]")
    with pytest.raises(ValueError, match="objet JSON"):
        create.run(Namespace(draft=str(array_file), go=False))


def test_create_goes_on_without_author_after_429_retries(mocker, tmp_path):
    create, _ = setup_create(mocker)
    mocker.patch.object(create.backlog, "find_author", side_effect=notion.NotionRateLimitError("429"))
    assert "Auteur non inscrit" in create.run(Namespace(draft=draft(tmp_path), go=True))


@pytest.mark.parametrize("error", [httpx.ReadTimeout("lent", request=REQUEST), notion.NotionRateLimitError("429")])
def test_author_unreadable_does_not_exit_with_an_error(mocker, error):
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(common.config, "NOTION_ANNUAIRE_DB", "directory")
    mocker.patch.object(author.config, "agent_user_email", return_value="camille@exemple.fr")
    mocker.patch.object(author.backlog, "find_author", side_effect=error)
    assert author.run(Namespace(team=[])) == "Auteur non inscrit : annuaire ou comptes Notion illisibles."


@pytest.mark.parametrize(
    ("name", "arguments", "expected"),
    [
        ("context", [], "## Emplois inclusifs"),
        ("duplicates", ["Titre test"], "- T (Cadrage, 1 mots communs) u"),
        ("author", [], "Auteur : Camille"),
        ("mockup", ["https://www.figma.com/board/AAAAAAAAAAAAAAAAAAAAAA/x"], "Lien Figma sans cadre précis"),
        ("template", [], "- Ticket PM"),
    ],
)
def test_read_scripts_cli_print_their_result(mocker, capsys, name, arguments, expected):
    script = import_module(f"skills.draft_ticket.scripts.{name}")
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(common.config, "NOTION_ANNUAIRE_DB", "directory")
    mocker.patch.object(common.config, "agent_user_email", return_value="camille@exemple.fr")
    mocker.patch("lib.backlog_storage.current_context", return_value=CONTEXT)
    mocker.patch("lib.backlog.find_author", return_value=AUTHOR)
    mocker.patch(
        "lib.backlog.find_duplicates",
        return_value=[{"title": "T", "url": "u", "status": "Cadrage", "shared": 1}],
    )
    call_main(mocker, script, *arguments)
    assert expected in capsys.readouterr().out


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            httpx.HTTPStatusError("401", request=REQUEST, response=httpx.Response(401, text="unauthorized")),
            "Notion répond 401 : unauthorized",
        ),
        (httpx.ConnectTimeout("lent", request=REQUEST), "Notion ne répond pas."),
        (notion.NotionRateLimitError("429"), "Notion limite les appels : réessayer dans une minute."),
    ],
)
def test_run_cli_turns_notion_errors_into_one_line(mocker, error, message):
    parser = argparse.ArgumentParser()
    mocker.patch("sys.argv", ["script.py"])
    with pytest.raises(SystemExit, match=message):
        common.run_cli(mocker.Mock(side_effect=error), parser)


def test_run_cli_prints_the_result(mocker, capsys):
    mocker.patch("sys.argv", ["script.py"])
    common.run_cli(lambda args: "résultat", argparse.ArgumentParser())
    assert capsys.readouterr().out == "résultat\n"


@pytest.mark.parametrize(
    ("base", "directory", "requested", "expected"),
    [
        (None, None, False, "NOTION_BACKLOG_DB absent"),
        ("db", None, False, None),
        ("db", None, True, "NOTION_ANNUAIRE_DB absent"),
        ("db", "directory", True, None),
    ],
)
def test_check_config_names_the_missing_variable(mocker, base, directory, requested, expected):
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", base)
    mocker.patch.object(common.config, "NOTION_ANNUAIRE_DB", directory)
    message = common.check_config(directory=requested)
    assert (message is None) if expected is None else message.startswith(expected)


def test_create_cli_reports_notion_rate_limiting(mocker, tmp_path):
    create, creation = setup_create(mocker)
    creation.side_effect = notion.NotionRateLimitError("429")
    with pytest.raises(SystemExit, match="Notion limite les appels"):
        call_main(mocker, create, draft(tmp_path), "--go")


def test_author_without_notion_account_says_they_will_not_be_set(mocker):
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(common.config, "NOTION_ANNUAIRE_DB", "directory")
    mocker.patch.object(common.config, "agent_user_email", return_value="camille@exemple.fr")
    mocker.patch.object(
        author.backlog, "find_author", return_value=backlog.Author("Camille", ["Designer"], ["e1"], None)
    )
    mocker.patch.object(author.backlog_storage, "current_context", return_value=CONTEXT)
    output = author.run(Namespace(team=["Emplois inclusifs et dispositifs réglementés"]))
    assert "Inscrit dans : personne (pas de compte Notion)" in output
    assert "Inscrit dans : UX" not in output


def test_create_without_go_reports_an_author_without_notion_account(mocker, tmp_path):
    create, _ = setup_create(mocker)
    mocker.patch.object(create.backlog, "find_author", return_value=backlog.Author("Camille", [], ["e1"], None))
    output = create.run(Namespace(draft=draft(tmp_path), go=False))
    assert "Auteur non inscrit : pas de compte Notion." in output


def test_create_without_go_refuses_when_the_ticket_was_just_created(mocker, tmp_path):
    create, creation = setup_create(mocker)
    mocker.patch("lib.notion.query_database", return_value=[{"url": "https://notion/deja"}])
    with pytest.raises(ValueError, match="https://notion/deja"):
        create.run(Namespace(draft=draft(tmp_path), go=False))
    creation.assert_not_called()


@pytest.mark.parametrize("name", ["author", "context", "create", "duplicates", "mockup", "template"])
def test_scripts_run_as_modules_from_the_repository_root(name):
    result = subprocess.run(
        [sys.executable, "-m", f"skills.draft_ticket.scripts.{name}", "--help"],
        cwd=Path(__file__).parent.parent,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("usage:")


def test_dod_1_mockup_without_conversation_says_so(mocker):
    mocker.patch.object(mockup.config, "FIGMA_ACCESS_TOKEN", "jeton")
    mocker.patch.object(mockup.config, "agent_conversation_id", return_value=None)
    read = mocker.patch.object(mockup.figma, "read_frames")
    assert mockup.run(Namespace(url=FRAME_LINK)).startswith("AUTOMETA_CONVERSATION_ID absent")
    read.assert_not_called()


def test_dod_1_mockup_shows_6_frames_and_says_how_many_it_left_out(mocker, tmp_path):
    mocker.patch.object(mockup.config, "FIGMA_ACCESS_TOKEN", "jeton")
    mocker.patch.object(mockup.config, "agent_conversation_id", return_value="conv-1")
    mocker.patch.object(mockup, "conversation_folder", return_value=tmp_path)
    frames = [Frame(id=f"2:{i}", name=f"Écran {i}", texts=[], width=100) for i in range(8)]
    mocker.patch.object(mockup.figma, "read_frames", return_value=frames)
    export = mocker.patch.object(mockup.figma, "export_images", return_value={})
    output = mockup.run(Namespace(url=FRAME_LINK))
    assert "6 cadres sur 8 : si celui de la demande manque, demander son lien." in output
    assert "## Cadre 6 : Écran 5" in output
    assert "Écran 6" not in output
    assert export.call_args.args[1] == frames[:6]


def test_run_cli_lets_an_unrelated_runtime_error_through(mocker):
    mocker.patch("sys.argv", ["script.py"])
    with pytest.raises(RuntimeError, match="bogue"):
        common.run_cli(mocker.Mock(side_effect=RuntimeError("bogue")), argparse.ArgumentParser())


def notion_answers(method, path, payload=None, version=None):
    """Réponses de Notion pour une création complète, sans ticket récent au même titre."""
    title = {"Nom": {"type": "title", "title": [{"plain_text": "Emplois inclusifs et dispositifs réglementés"}]}}
    epic = {
        "Nom": {"type": "title", "title": [{"plain_text": "RUN EMPLOIS"}]},
        "Pizza team": {"relation": [{"id": "e1"}]},
    }
    return {
        ("GET", "databases/db"): {
            "properties": {
                "Pizza team": {"type": "relation", "relation": {"database_id": "teams-db"}},
                "Epic - feuille de route": {"type": "relation", "relation": {"database_id": "epics-db"}},
                "Statut": {"type": "select", "select": {"options": [{"name": "Cadrage"}, {"name": "𝗗𝗘𝗩 En prod"}]}},
                "Type": {"type": "multi_select", "multi_select": {"options": [{"name": "Fonctionnalité"}]}},
                "Squad(s) bizdev": {"type": "multi_select", "multi_select": {"options": []}},
                "Label ": {"type": "multi_select", "multi_select": {"options": []}},
            }
        },
        ("POST", "databases/teams-db/query"): {"results": [{"id": "e1", "properties": title}], "has_more": False},
        ("GET", "databases/epics-db"): {
            "properties": {
                "Statut": {
                    "status": {
                        "options": [{"id": "s1", "name": "Archivé"}],
                        "groups": [{"name": "Complete", "option_ids": ["s1"]}],
                    }
                }
            }
        },
        ("POST", "databases/epics-db/query"): {"results": [{"id": "p1", "properties": epic}], "has_more": False},
        ("POST", "databases/db/query"): {"results": [], "has_more": False},
        ("GET", "custom_emojis?name=autometa"): {"results": [{"id": "emoji-1", "name": "autometa"}]},
        ("POST", "pages"): {"id": "p", "url": "https://notion/p"},
    }[method, path]


def test_dod_4_create_with_go_sends_the_real_payload_to_notion(mocker, tmp_path):
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(common.config, "NOTION_ANNUAIRE_DB", "directory")
    mocker.patch.object(common.config, "agent_user_email", return_value="camille@exemple.fr")
    mocker.patch.object(create.backlog_storage, "current_context", return_value=CONTEXT)
    mocker.patch.object(create.backlog, "find_author", return_value=AUTHOR)
    request = mocker.patch("lib.notion.notion_request", side_effect=notion_answers)
    body = ":autometa: Les employeurs gardent l'accès.\n\n## Attendu\n- Masquer après 2 ans\n- Maquette : [lien](https://x.fr)"
    assert create.run(Namespace(draft=draft(tmp_path, body=body), go=True)) == "Ticket créé : https://notion/p"
    payload = request.call_args_list[-1].args[2]
    assert payload["properties"] == {
        "Nom": {"title": [{"text": {"content": "Masquer les candidatures anciennes"}}]},
        "Pizza team": {"relation": [{"id": "e1"}]},
        "Statut": {"select": {"name": "Cadrage"}},
        "Type": {"multi_select": [{"name": "Fonctionnalité"}]},
        "Epic - feuille de route": {"relation": [{"id": "p1"}]},
        "POM": {"people": [{"id": "u1"}]},
    }
    assert [b["type"] for b in payload["children"]] == [
        "paragraph",
        "heading_2",
        "bulleted_list_item",
        "bulleted_list_item",
    ]
    opening = payload["children"][0]["paragraph"]["rich_text"]
    assert opening[0]["mention"]["custom_emoji"]["id"] == "emoji-1"
    assert opening[2]["text"]["content"] == "Les employeurs gardent l'accès."


OTHER_LINK = "https://www.notion.so/espace/Ticket-exemplaire-99999999888877776666555555555555"


def setup_template(mocker):
    mocker.patch.object(common.config, "NOTION_BACKLOG_DB", "db")
    mocker.patch.object(template.backlog_storage, "current_context", return_value=CONTEXT)
    sections = [backlog_templates.Section("Contexte", "contexte", "b1", 3, False, False, [])]
    return mocker.patch.object(template.backlog_templates, "outline", return_value=sections)


def test_dod_1_template_script_lists_templates_link_and_autometa_format(mocker):
    outline = setup_template(mocker)
    assert template.run(Namespace(link=None)).split("\n") == [
        "Modèles du Backlog :",
        "- Ticket PM — 11111111-2222-3333-4444-555555555555",
        "- Coller le lien d'une page",
        "- Format Autometa (sans modèle)",
    ]
    outline.assert_not_called()


@pytest.mark.parametrize(
    ("link", "header"),
    [
        ("11111111-2222-3333-4444-555555555555", "Modèle du Backlog"),
        ("https://www.notion.so/espace/Ticket-PM-11111111222233334444555555555555?pvs=4", "Modèle du Backlog"),
        (OTHER_LINK, "Page quelconque : ni son contenu ni ses propriétés ne seront recopiés"),
    ],
)
def test_dod_1_template_script_marks_a_page_outside_the_backlog_templates(mocker, link, header):
    outline = setup_template(mocker)
    assert template.run(Namespace(link=link)).split("\n") == [header, "", "- Contexte"]
    outline.assert_called_once_with(notion.db_id_from_url(link))


def test_template_script_compares_template_ids_like_create(mocker):
    setup_template(mocker)
    undashed = {**CONTEXT, "templates": [{"id": "11111111222233334444555555555555", "name": "Ticket PM"}]}
    mocker.patch.object(template.backlog_storage, "current_context", return_value=undashed)
    link = "11111111-2222-3333-4444-555555555555"
    assert template.run(Namespace(link=link)).startswith("Modèle du Backlog")
    assert create.resolve(
        {
            "title": "T",
            "teams": [CONTEXT["teams"][0]["name"]],
            "status": "Cadrage",
            "types": ["Fonctionnalité"],
            "template": link,
            "sections": {"Solution": "x"},
        },
        undashed,
        None,
    ).is_backlog_template


@pytest.mark.parametrize(
    ("link", "error", "expected"),
    [
        ("https://www.notion.so/espace/sans-identifiant", None, "Ce n'est pas un lien de page Notion"),
        (OTHER_LINK, ValueError("Page illisible par Autometa"), "Page illisible par Autometa"),
    ],
)
def test_template_script_says_why_a_page_is_not_read(mocker, link, error, expected):
    setup_template(mocker).side_effect = error
    assert template.run(Namespace(link=link)).startswith(expected)


TEMPLATE_ID = "11111111-2222-3333-4444-555555555555"
TEMPLATE_SECTIONS = {"Contexte et besoin": "Les employeurs gardent l'accès.\n\n- Après 2 ans", "Solution": "Masquer"}


def template_draft(tmp_path, **fields):
    return draft(tmp_path, **{"body": None, "template": TEMPLATE_ID, "sections": TEMPLATE_SECTIONS, **fields})


def setup_template_create(mocker, properties=None):
    create, creation = setup_create(mocker)
    sections = [
        backlog_templates.Section("🌎 Contexte et besoin*", "contexte et besoin", "b1", 3, False, False, []),
        backlog_templates.Section("Solution", "solution", "b2", 3, False, False, []),
        backlog_templates.Section("💬 Espace recette", "espace recette", "b3", 3, True, True, []),
    ]
    mocker.patch.object(create.backlog_creation.backlog_templates, "outline", return_value=sections)
    mocker.patch("lib.notion.data_sources", return_value=[{"id": "ds", "name": "Backlog"}])
    mocker.patch("lib.notion.notion_request", return_value={"properties": properties or {}})
    return create, creation


def test_dod_5_presets_and_overrides_are_shown_by_the_dry_run(mocker, tmp_path, capsys):
    properties = {
        "Statut": {"type": "select", "select": {"name": "Métier"}},
        "Label": {"type": "multi_select", "multi_select": [{"name": "Urgent"}]},
    }
    create, creation = setup_template_create(mocker, properties)
    tail = "## À trancher\n- Délai ?"
    call_main(mocker, create, template_draft(tmp_path, tail=tail))
    lines = capsys.readouterr().out.strip().split("\n")
    creation.assert_not_called()
    assert lines[0] == "Vérification seulement (sans --go) : rien n'est créé."
    assert lines[-7:] == [
        'La page pose : {"Statut": "Métier", "Label": ["Urgent"]}',
        "Le brouillon remplace : Statut",
        "## 🌎 Contexte et besoin* : 2 blocs",
        "## Solution : 1 blocs",
        f"{create.backlog_creation.MARKER} Les employeurs gardent l'accès.",
        "Fin du ticket : 2 blocs",
        "Rubriques de suivi laissées vides : 💬 Espace recette",
    ]


def test_dod_6_dry_run_says_a_page_outside_the_backlog_templates_is_not_copied(mocker, tmp_path):
    create, _ = setup_template_create(mocker)
    output = create.run(Namespace(draft=template_draft(tmp_path, template=OTHER_LINK), go=False))
    assert "La page pose : rien\nLe brouillon remplace : rien" in output
    assert output.endswith("Page quelconque : ni son contenu ni ses propriétés ne seront recopiés")


def test_dod_5_dry_run_names_relations_and_shows_the_emptied_properties(mocker, tmp_path):
    properties = {
        "Nom": {"type": "title", "title": [{"plain_text": "Ticket exemplaire"}]},
        "Statut": {"type": "select", "select": {"name": "Métier"}},
        "Pizza team": {"type": "relation", "relation": [{"id": "e1"}, {"id": "e9"}]},
        "Epic - feuille de route": {"type": "relation", "relation": [{"id": "p1"}]},
        "POM": {"type": "people", "people": [{"id": "u9", "name": "Quelqu'un"}]},
    }
    create, _ = setup_template_create(mocker, properties)
    output = create.run(Namespace(draft=template_draft(tmp_path, template=OTHER_LINK, epic=None), go=False))
    team = CONTEXT["teams"][0]["name"]
    assert (
        f'La page pose : {{"Statut": "Métier", "Pizza team": ["{team}", "e9"], '
        '"Epic - feuille de route": ["RUN EMPLOIS"], "POM": ["Quelqu\'un"]}'
    ) in output
    assert "Le brouillon remplace : Pizza team, Statut, POM, Epic - feuille de route (vidé)" in output


def test_dod_8_draft_without_template_keeps_the_body_path(mocker, tmp_path):
    create, _ = setup_create(mocker)
    prepare = mocker.spy(create.backlog_creation, "prepare")
    from_template = mocker.spy(create.backlog_creation, "prepare_from_template")
    output = create.run(Namespace(draft=draft(tmp_path), go=False))
    prepare.assert_called_once()
    from_template.assert_not_called()
    assert "Corps : 1 blocs" in output
    assert "La page pose" not in output


@pytest.mark.parametrize(
    ("template", "page_id", "is_backlog_template"),
    [
        (TEMPLATE_ID, TEMPLATE_ID, True),
        ("https://www.notion.so/espace/Ticket-PM-11111111222233334444555555555555?pvs=4", TEMPLATE_ID, True),
        ("11111111222233334444555555555555", TEMPLATE_ID, True),
        (OTHER_LINK, "99999999-8888-7777-6666-555555555555", False),
    ],
)
def test_dod_4_resolve_reads_the_template_link_or_id(template, page_id, is_backlog_template):
    values = {"title": "T", "teams": ["Emplois inclusifs et dispositifs réglementés"], "status": "Cadrage"}
    values |= {"types": ["Fonctionnalité"], "template": template, "sections": {"Solution": "x"}, "tail": "## Sources"}
    ticket = create.resolve(values, CONTEXT, None)
    assert (ticket.template, ticket.is_backlog_template) == (page_id, is_backlog_template)
    assert (ticket.body, ticket.sections, ticket.tail) == ("", {"Solution": "x"}, "## Sources")


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"sections": None}, "Le champ sections du brouillon doit être un objet non vide"),
        ({"sections": {}}, "Le champ sections du brouillon doit être un objet non vide"),
        ({"sections": ["Solution"]}, "Le champ sections du brouillon doit être un objet non vide"),
        ({"sections": {"Solution": ["x"]}}, "Le champ sections du brouillon doit être un objet non vide"),
        ({"tail": ["## Sources"]}, "Le champ tail du brouillon doit être un texte"),
        ({"body": "Texte"}, "Avec un modèle, le contenu va dans sections, pas dans body"),
        ({"template": "https://www.notion.so/espace/sans-identifiant"}, "Ce n'est pas un lien de page Notion"),
    ],
)
def test_create_refuses_a_malformed_template_draft(mocker, tmp_path, fields, message):
    create, creation = setup_template_create(mocker)
    with pytest.raises(ValueError, match=message):
        create.run(Namespace(draft=template_draft(tmp_path, **fields), go=False))
    creation.assert_not_called()


def test_dod_2_create_with_go_creates_from_the_chosen_page(mocker, tmp_path):
    create, creation = setup_template_create(mocker)
    from_template = mocker.patch.object(
        create.backlog_creation, "create_from_template", return_value=("p", "https://notion/p")
    )
    path = template_draft(tmp_path)
    assert create.run(Namespace(draft=path, go=True)) == "Ticket créé : https://notion/p"
    assert from_template.call_args.args[0].template == TEMPLATE_ID
    creation.assert_not_called()
    assert not Path(path).exists()


def test_dod_7_error_while_filling_lists_the_missing_sections(mocker, tmp_path, capsys):
    create, creation = setup_template_create(mocker)
    partial = create.backlog_creation.PartialTicket("https://notion/p", ["Solution", "fin de ticket"])
    mocker.patch.object(create.backlog_creation, "create_from_template", side_effect=partial)
    path = template_draft(tmp_path)
    call_main(mocker, create, path, "--go")
    assert capsys.readouterr().out == (
        "Ticket créé mais incomplet : https://notion/p. Manque : Solution, fin de ticket. "
        "Compléter dans Notion, ne pas relancer --go.\n"
    )
    creation.assert_not_called()
    assert not Path(path).exists()
