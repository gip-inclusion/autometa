import pytest

from lib import backlog


def notion_title(text):
    return {"type": "title", "title": [{"plain_text": text}]}


def relation(*ids):
    return {"type": "relation", "relation": [{"id": i} for i in ids]}


def page(id_, title, status=None, url="", **relations):
    props = {"Nom": notion_title(title)}
    if status:
        props["Statut"] = {"type": "select", "select": {"name": status}}
    for name, ids in relations.items():
        props[name.replace("_", " ")] = relation(*ids)
    return {"id": id_, "url": url, "properties": props}


def response(*pages, cursor=None):
    return {"results": list(pages), "has_more": cursor is not None, "next_cursor": cursor}


def test_recent_titles_asks_notion_for_the_15_latest_titled_tickets(mocker):
    query = mocker.patch("lib.notion.query_database", return_value=[page("a", "A "), page("c", "C")])
    assert backlog.recent_titles("e1") == ["A", "C"]
    assert query.call_args.kwargs["limit"] == 15
    assert query.call_args.kwargs["sorts"] == [{"timestamp": "created_time", "direction": "descending"}]
    assert {"property": "Nom", "title": {"is_not_empty": True}} in query.call_args.kwargs["filter"]["and"]


def test_find_author_reads_a_single_record(mocker):
    mocker.patch.object(backlog.config, "NOTION_ANNUAIRE_DB", "directory")
    query = mocker.patch("lib.notion.query_database", return_value=[page("f1", "Premiere")])
    mocker.patch.object(backlog, "notion_user", return_value=None)
    assert backlog.find_author("x@exemple.fr").name == "Premiere"
    assert query.call_args.kwargs["limit"] == 1


def epics_schema(*groups):
    status = {"options": [{"id": "s1", "name": "Archivé"}], "groups": list(groups)}
    return {"properties": {"Statut": {"type": "status", "status": status}}}


def test_active_epics_refuses_a_schema_without_a_complete_group(mocker):
    mocker.patch("lib.notion.notion_request", return_value=epics_schema({"name": "Terminé", "option_ids": ["s1"]}))
    with pytest.raises(ValueError, match="Groupe Complete introuvable dans le schéma des épics"):
        backlog.active_epics("epics")


def test_active_epics_reads_every_epic_when_the_complete_group_is_empty(mocker):
    mocker.patch("lib.notion.notion_request", return_value=epics_schema({"name": "Complete", "option_ids": []}))
    query = mocker.patch("lib.notion.query_database", return_value=[page("p1", "RUN EMPLOIS")])
    assert backlog.active_epics("epics") == [page("p1", "RUN EMPLOIS")]
    query.assert_called_once_with("epics", filter=None)


@pytest.mark.parametrize("label", ["Label ", "Label"])
def test_backlog_schema_finds_columns_whatever_their_edge_spaces(mocker, label):
    mocker.patch.object(backlog.config, "NOTION_BACKLOG_DB", "backlog")
    properties = {
        "Pizza team ": {"type": "relation", "relation": {"database_id": "teams"}},
        "Epic - feuille de route": {"type": "relation", "relation": {"database_id": "epics"}},
        "Statut": {"type": "select", "select": {"options": [{"name": "Cadrage"}]}},
        "Type": {"type": "multi_select", "multi_select": {"options": [{"name": "Bug"}]}},
        "Squad(s) bizdev": {"type": "multi_select", "multi_select": {"options": []}},
        label: {"type": "multi_select", "multi_select": {"options": [{"name": "Urgent"}]}},
    }
    mocker.patch("lib.notion.notion_request", return_value={"properties": properties})
    schema = backlog.backlog_schema()
    assert (schema["teams"], schema["labels"], schema["label_property"]) == ("teams", ["Urgent"], label)
    assert schema["columns"]["Pizza team "] == "relation"


def test_dod_2_load_context_groups_epics_and_titles_by_team(mocker):
    mocker.patch.object(backlog.config, "NOTION_BACKLOG_DB", "backlog")
    schema = {
        "properties": {
            "Pizza team": {"type": "relation", "relation": {"database_id": "teams"}},
            "Epic - feuille de route": {"type": "relation", "relation": {"database_id": "epics"}},
            "Statut": {"type": "select", "select": {"options": [{"name": "Cadrage"}, {"name": "Annulé"}]}},
            "Type": {"type": "multi_select", "multi_select": {"options": [{"name": "Bug"}]}},
            "Squad(s) bizdev": {"type": "multi_select", "multi_select": {"options": [{"name": "Inclusion"}]}},
            "Label ": {"type": "multi_select", "multi_select": {"options": [{"name": "Urgent"}, {"name": "UX"}]}},
        },
        "data_sources": [{"id": "ds", "name": "Backlog"}],
    }
    payloads = {}
    tickets = {
        "e1": response(page("t1", "Modale DORA")),
        "e2": response(page("t2", "Fiche salarié")),
    }

    epic_status = {
        "options": [{"id": "s1", "name": "𝗣𝗥𝗘𝗩𝗨 ce trimestre"}, {"id": "s2", "name": "𝗘𝗡 𝗣𝗥𝗢𝗗 ce trimestre"}],
        "groups": [
            {"name": "To-do", "option_ids": ["s1"]},
            {"name": "In progress", "option_ids": []},
            {"name": "Complete", "option_ids": ["s2"]},
        ],
    }

    def notion(method, path, payload=None, version=None):
        if method == "GET":
            return {
                "databases/backlog": schema,
                "databases/epics": {"properties": {"Statut": {"type": "status", "status": epic_status}}},
                "data_sources/ds/templates?page_size=100": {
                    "templates": [{"id": "m1", "name": "Ticket PM", "is_default": True}],
                    "has_more": False,
                },
            }[path]
        base = path.split("/")[1]
        payloads[base] = payload
        if base == "backlog":
            return tickets[payload["filter"]["and"][0]["relation"]["contains"]]
        return {
            "teams": response(page("e1", "Prescription "), page("e2", "Emplois")),
            "epics": response(
                page("p1", "DORA - RUN", Pizza_team=["e1"]), page("p2", "RUN EMPLOIS", Pizza_team=["e2"])
            ),
        }[base]

    mocker.patch("lib.notion.notion_request", side_effect=notion)
    context = backlog.load_context()
    assert (context["statuses"], context["types"]) == (["Cadrage", "Annulé"], ["Bug"])
    assert (context["squads"], context["labels"]) == (["Inclusion"], ["Urgent", "UX"])
    assert (context["data_source_id"], context["templates"]) == ("ds", [{"id": "m1", "name": "Ticket PM"}])
    assert context["teams"] == [
        {
            "id": "e1",
            "name": "Prescription",
            "epics": [{"id": "p1", "name": "DORA - RUN"}],
            "recent_titles": ["Modale DORA"],
        },
        {
            "id": "e2",
            "name": "Emplois",
            "epics": [{"id": "p2", "name": "RUN EMPLOIS"}],
            "recent_titles": ["Fiche salarié"],
        },
    ]
    assert payloads["teams"]["filter"] == {
        "and": [
            {"property": "Activité", "select": {"equals": "Actif"}},
            {"property": "Type", "select": {"equals": "Équipe produit"}},
        ]
    }
    assert payloads["epics"]["filter"] == {
        "and": [{"property": "Statut", "status": {"does_not_equal": "𝗘𝗡 𝗣𝗥𝗢𝗗 ce trimestre"}}]
    }
    assert payloads["backlog"]["sorts"] == [{"timestamp": "created_time", "direction": "descending"}]
    assert payloads["backlog"]["filter"]["and"][1] == {"property": "Statut", "select": {"does_not_equal": "Annulé"}}


def test_format_context_lists_allowed_statuses_types_and_sorted_teams():
    context = {
        "generated_at": "2026-10-30T02:00:00+00:00",
        "statuses": ["Archivé", "Bac à sable 🏝️", "Cadrage", "𝗗𝗘𝗩 En prod"],
        "types": ["Fonctionnalité", "Bug"],
        "squads": ["Inclusion"],
        "labels": ["Urgent", "UX"],
        "templates": [{"id": "m1", "name": "Ticket PM"}, {"id": "m2", "name": "Bug"}],
        "teams": [
            {"id": "e2", "name": "Prescription", "epics": [], "recent_titles": ["Modale DORA"]},
            {"id": "e1", "name": "Emplois", "epics": [{"id": "p", "name": "RUN EMPLOIS"}], "recent_titles": []},
        ],
    }
    assert backlog.format_context(context) == (
        "# Backlog unifié (au 2026-10-30)\n\n"
        "- Statuts proposables : Bac à sable 🏝️ ; Cadrage\n- Types : Fonctionnalité ; Bug\n"
        "- Squads bizdev : Inclusion\n- Labels : Urgent ; UX\n\n"
        "# Modèles du Backlog\n\n- Ticket PM — m1\n- Bug — m2\n\n"
        "# Équipes produit actives\n\n"
        "## Emplois\n- Épics actifs : RUN EMPLOIS\n- Tickets récents : aucun\n\n"
        "## Prescription\n- Tickets récents :\n  - Modale DORA\n"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Masquer aux employeurs les candidatures non acceptées",
            ["Masquer", "employeurs", "candidatures", "acceptées"],
        ),
        ("Afficher une modale pour les prescripteurs", ["modale", "prescripteurs"]),
        ("le la de", []),
        ("Permettre à l’employeur d'exporter la liste", ["employeur", "exporter", "liste"]),
        ("[DATA] Exporter les candidatures", ["Exporter", "candidatures"]),
    ],
)
def test_keywords(text, expected):
    assert backlog.keywords(text) == expected


def test_dod_3_find_duplicates_ranks_and_drops_weak_matches(mocker):
    mocker.patch.object(backlog.config, "NOTION_BACKLOG_DB", "backlog")
    mocker.patch(
        "lib.notion.notion_request",
        return_value=response(
            page("a", "Masquer les candidatures des employeurs", status="Cadrage", url="u-a"),
            page("b", "Candidatures : export CSV", status="Métier", url="u-b"),
            page("c", "Masquer candidatures employeurs non acceptées", status="Bac à sable 🏝️", url="u-c"),
        ),
    )
    found = backlog.find_duplicates("Masquer aux employeurs les candidatures non acceptées")
    assert [t["url"] for t in found] == ["u-c", "u-a"]
    assert found[0] == {
        "title": "Masquer candidatures employeurs non acceptées",
        "url": "u-c",
        "status": "Bac à sable 🏝️",
        "shared": 4,
    }


def test_dod_3_find_duplicates_requires_half_of_the_keywords(mocker):
    mocker.patch.object(backlog.config, "NOTION_BACKLOG_DB", "backlog")
    mocker.patch(
        "lib.notion.notion_request",
        return_value=response(
            page("a", "Export des candidatures employeurs", url="u-a"),
            page("b", "Export candidatures employeurs prescripteurs DDETS", url="u-b"),
        ),
    )
    found = backlog.find_duplicates("Export mensuel des candidatures employeurs prescripteurs DDETS GEIQ")
    assert [t["url"] for t in found] == ["u-b"]


def test_dod_3_find_duplicates_compares_word_starts(mocker):
    mocker.patch.object(backlog.config, "NOTION_BACKLOG_DB", "backlog")
    mocker.patch(
        "lib.notion.notion_request",
        return_value=response(
            page("a", "Afficher le salarié", url="u-a"),
            page("b", "Modifier la fiche du salarié", url="u-b"),
        ),
    )
    found = backlog.find_duplicates("Modifier la fiche salarié")
    assert [t["url"] for t in found] == ["u-b"]


def test_dod_3_find_duplicates_keeps_word_starts_after_a_typographic_apostrophe(mocker):
    mocker.patch.object(backlog.config, "NOTION_BACKLOG_DB", "backlog")
    mocker.patch(
        "lib.notion.notion_request",
        return_value=response(page("a", "Permettre à l’employeur d’exporter la fiche", url="u-a")),
    )
    found = backlog.find_duplicates("Exporter la fiche employeur")
    assert [t["url"] for t in found] == ["u-a"]


def test_find_duplicates_reads_at_most_the_300_latest_edited_tickets(mocker):
    mocker.patch.object(backlog.config, "NOTION_BACKLOG_DB", "backlog")
    query = mocker.patch("lib.notion.query_database", return_value=[])
    backlog.find_duplicates("Masquer les candidatures")
    assert query.call_args.kwargs["limit"] == 300
    assert query.call_args.kwargs["sorts"] == [{"timestamp": "last_edited_time", "direction": "descending"}]


def test_dod_3_find_duplicates_ignores_a_single_keyword_title(mocker):
    mocker.patch("lib.notion.notion_request", side_effect=AssertionError("aucune requête attendue"))
    assert backlog.find_duplicates("Export") == []


@pytest.mark.parametrize(
    ("roles", "author_teams", "targets", "field"),
    [
        (["Responsable d'équipe"], ["e1"], ["e1"], "POM"),
        (["Responsable d'équipe"], ["e1"], ["e2"], "Contributeurs"),
        (["Designer"], ["e1"], ["e2"], "UX"),
        (["Dev"], [], ["e1"], "Développeurs"),
        (["Data analyst"], [], ["e1"], "Développeurs"),
        (["Chargé.e de déploiement"], ["e1"], ["e1"], "Contributeurs"),
        ([], [], ["e1"], "Contributeurs"),
    ],
)
def test_dod_3_author_field(roles, author_teams, targets, field):
    author = backlog.Author(name="x", roles=roles, teams=author_teams, notion_id="u")
    assert backlog.author_field(author, targets) == field


@pytest.mark.parametrize(
    ("records", "accounts", "expected"),
    [
        (True, True, backlog.Author(name="Camille", roles=["Designer"], teams=["e1"], notion_id="u1")),
        (True, False, backlog.Author(name="Fiche Camille", roles=["Designer"], teams=["e1"], notion_id=None)),
        (False, True, backlog.Author(name="Camille", roles=[], teams=[], notion_id="u1")),
        (False, False, None),
    ],
)
def test_dod_3_find_author_from_what_exists(mocker, records, accounts, expected):
    mocker.patch.object(backlog.config, "NOTION_ANNUAIRE_DB", "directory")
    record = {
        "id": "f",
        "properties": {
            "Nom": notion_title("Fiche Camille"),
            "Rôle": {"type": "multi_select", "multi_select": [{"name": "Designer"}]},
            "🍕 Équipes": relation("e1"),
        },
    }
    people = [
        {"id": "u1", "type": "person", "name": "Camille", "person": {"email": "camille@exemple.fr"}},
        {"id": "b1", "type": "bot", "name": "Robot"},
    ]
    mocker.patch(
        "lib.notion.notion_request",
        side_effect=[
            response(record) if records else response(),
            {"results": people if accounts else [], "has_more": False},
        ],
    )
    assert backlog.find_author("Camille@exemple.fr") == expected


def test_notion_user_paginates(mocker):
    call = mocker.patch(
        "lib.notion.notion_request",
        side_effect=[
            {
                "results": [{"id": "u0", "type": "person", "person": {"email": "autre@exemple.fr"}}],
                "has_more": True,
                "next_cursor": "c1",
            },
            {
                "results": [
                    {"id": "u1", "type": "person", "name": "Camille", "person": {"email": "camille@exemple.fr"}}
                ],
                "has_more": False,
            },
        ],
    )
    assert backlog.notion_user("camille@exemple.fr") == ("u1", "Camille")
    assert "start_cursor=c1" in call.call_args_list[1].args[1]


def test_list_templates_reads_the_data_source_templates_with_the_recent_api_version(mocker):
    request = mocker.patch(
        "lib.notion.notion_request",
        return_value={"templates": [{"id": "m1", "name": "Ticket PM", "is_default": False}], "has_more": False},
    )
    assert backlog.list_templates("ds") == [{"id": "m1", "name": "Ticket PM"}]
    request.assert_called_once_with("GET", "data_sources/ds/templates?page_size=100", version="2026-03-11")
