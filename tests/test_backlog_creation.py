import re

import httpx
import pytest

from lib import backlog_creation as creation
from lib import backlog_templates as templates


def ticket(**fields):
    values = {
        "title": "Masquer les candidatures anciennes",
        "body": ":autometa: Les employeurs gardent l'accès.",
        "teams": ["e1"],
        "status": "Cadrage",
        "types": ["Fonctionnalité"],
    }
    values.update(fields)
    return creation.Ticket(**values)


FIGMA = "https://www.figma.com/design/AbCdEfGhIjKlMnOpQrStUv/Maquette"
STATUSES = ["Archivé", "Bac à sable 🏝️", "Métier", "Cadrage", "𝗗𝗘𝗩 Prêt à développer", "𝗗𝗘𝗩 Ce sprint", "𝗗𝗘𝗩 En prod"]
BACKLOG_COLUMNS = {
    "Nom": "title",
    "Statut": "select",
    "Priorité": "relation",
    "Label ": "multi_select",
    "POM": "people",
    "Epic - feuille de route": "relation",
    "Note": "rich_text",
    "Estimation": "number",
    "Période": "date",
    "Figma": "url",
    "Contact": "email",
    "Téléphone": "phone_number",
    "Documentation à maj": "checkbox",
    "Vide": "multi_select",
}
SCHEMA = {
    "teams": "te-ams",
    "epics": "e-pics",
    "statuses": STATUSES,
    "types": ["Fonctionnalité", "Bug"],
    "columns": BACKLOG_COLUMNS,
}


def schema(**fields):
    return {**SCHEMA, **fields}


def test_dod_4_build_properties_sets_only_allowed_fields():
    props = creation.build_properties(ticket(figma=FIGMA, epic="p1", author_field="UX", author_notion_id="u1"), SCHEMA)
    assert props == {
        "Nom": {"title": [{"text": {"content": "Masquer les candidatures anciennes"}}]},
        "Pizza team": {"relation": [{"id": "e1"}]},
        "Statut": {"select": {"name": "Cadrage"}},
        "Type": {"multi_select": [{"name": "Fonctionnalité"}]},
        "Figma": {"url": FIGMA},
        "Epic - feuille de route": {"relation": [{"id": "p1"}]},
        "UX": {"people": [{"id": "u1"}]},
    }


@pytest.mark.parametrize("label", ["Label ", "Label"])
def test_dod_5_build_properties_sets_squads_labels_and_doc_update(label):
    props = creation.build_properties(
        ticket(squads=["S1"], labels=["L1"], doc_update=True),
        schema(squads=["S1"], labels=["L1"], label_property=label),
    )
    assert props["Squad(s) bizdev"] == {"multi_select": [{"name": "S1"}]}
    assert props[label] == {"multi_select": [{"name": "L1"}]}
    assert props["Documentation à maj"] == {"checkbox": True}


@pytest.mark.parametrize(
    ("fields", "message"),
    [({"squads": ["X"]}, "Squad inconnue : .* Valeurs : S1"), ({"labels": ["X"]}, "Label inconnu : .* Valeurs : L1")],
)
def test_dod_5_build_properties_refuses_values_outside_the_schema(fields, message):
    with pytest.raises(ValueError, match=message):
        creation.build_properties(ticket(**fields), schema(squads=["S1"], labels=["L1"]))


def test_dod_5_build_properties_empties_squads_and_labels_given_as_empty_lists():
    props = creation.build_properties(
        ticket(squads=[], labels=[]), schema(squads=["S1"], labels=["L1"], label_property="Label ")
    )
    assert (props["Squad(s) bizdev"], props["Label "]) == ({"multi_select": []}, {"multi_select": []})


def test_build_properties_omits_empty_extra_fields():
    props = creation.build_properties(ticket(), schema(squads=["S1"], labels=["L1"]))
    assert not {"Squad(s) bizdev", "Label ", "Documentation à maj"} & props.keys()


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"status": "𝗗𝗘𝗩 En prod"}, "Statut non proposable : .* Valeurs : Bac à sable 🏝️, Métier, Cadrage, 𝗗𝗘𝗩 Prêt"),
        ({"status": "𝗗𝗘𝗩 Ce sprint"}, "Statut non proposable"),
        ({"status": "stand-by"}, "Statut non proposable"),
        ({"types": ["Épopée"]}, "Type inconnu : .* Valeurs : Fonctionnalité, Bug"),
        ({"types": ["Tâche"]}, "Type inconnu"),
        ({"types": []}, "Type inconnu"),
        ({"teams": []}, "Au moins une équipe"),
        ({"author_field": "Responsable(s)", "author_notion_id": "u1"}, "Champ d'auteur inconnu"),
        ({"author_field": "Responsable(s)"}, "Champ d'auteur inconnu"),
    ],
)
def test_dod_4_build_properties_refuses(fields, message):
    with pytest.raises(ValueError, match=message):
        creation.build_properties(ticket(**fields), SCHEMA)


def paragraph(text):
    return {"type": "paragraph", "paragraph": {"rich_text": [{"type": "text", "text": {"content": text}}]}}


def notion_blocks(markdown):
    return creation.notion.markdown_to_blocks(markdown)


MENTION = {"type": "mention", "mention": {"type": "custom_emoji", "custom_emoji": {"id": "emoji-1"}}}


def test_dod_4_place_marker_inserts_the_emoji():
    blocks = creation.place_marker([paragraph(":autometa: Les employeurs gardent l'accès.")], "emoji-1")
    texts = blocks[0]["paragraph"]["rich_text"]
    assert texts[0] == MENTION
    assert texts[1]["text"]["content"] == " "
    assert texts[2]["text"]["content"] == "Les employeurs gardent l'accès."


def test_place_marker_without_emoji_keeps_the_text_once():
    blocks = creation.place_marker([paragraph(":autometa: Texte")], None)
    assert [t["text"]["content"] for t in blocks[0]["paragraph"]["rich_text"]] == [":autometa:", " ", "Texte"]


def test_place_marker_adds_a_missing_marker():
    blocks = creation.place_marker([paragraph("Texte")], "emoji-1")
    assert blocks[0]["paragraph"]["rich_text"][0] == MENTION
    assert [t["text"]["content"] for t in blocks[0]["paragraph"]["rich_text"][1:]] == [" ", "Texte"]


@pytest.mark.parametrize("texts", [[], ["Texte"]])
def test_place_marker_opens_a_body_that_starts_with_a_heading_with_a_new_paragraph(texts):
    title = {"type": "heading_2", "heading_2": {"rich_text": []}}
    blocks = creation.place_marker([title, *[paragraph(t) for t in texts]], "emoji-1")
    assert blocks[0]["paragraph"]["rich_text"] == [MENTION]
    assert blocks[1:] == [title, *[paragraph(t) for t in texts]]


@pytest.mark.parametrize("body", ["## Périmètre\n- x\n\n**Version A**", "## Attendu\n\n**Version A**\n- x"])
def test_place_marker_leaves_a_later_paragraph_alone(body):
    blocks = creation.place_marker(notion_blocks(body), "emoji-1")
    assert blocks[0]["paragraph"]["rich_text"] == [MENTION]
    later = [b["paragraph"]["rich_text"] for b in blocks[1:] if b["type"] == "paragraph"]
    assert [[t["text"]["content"] for t in texts] for texts in later] == [["Version A"]]


def test_dod_4_check_body_refuses_a_title_in_the_body():
    with pytest.raises(ValueError, match="le titre ne va pas dans le corps"):
        creation.check_body(ticket(body="\n# Un titre\n\nTexte"))


def test_autometa_emoji_filters_by_name(mocker):
    call = mocker.patch("lib.notion.notion_request", return_value={"results": [{"id": "e", "name": "autometa"}]})
    assert creation.autometa_emoji() == "e"
    assert "name=autometa" in call.call_args.args[1]


def test_autometa_emoji_ignores_another_name_first(mocker):
    results = [{"id": "x", "name": "autometa-beta"}, {"id": "e", "name": "autometa"}]
    mocker.patch("lib.notion.notion_request", return_value={"results": results})
    assert creation.autometa_emoji() == "e"


def test_autometa_emoji_missing(mocker):
    mocker.patch("lib.notion.notion_request", return_value={"results": []})
    assert creation.autometa_emoji() is None


def notion_page(id_, title, teams=()):
    return {
        "id": id_,
        "properties": {
            "Nom": {"type": "title", "title": [{"plain_text": title}]},
            "Pizza team": {"relation": [{"id": e} for e in teams]},
        },
    }


EMPLOIS = notion_page("e1", "Emplois")
RUN = notion_page("p1", "RUN", teams=("e1",))


@pytest.mark.parametrize(
    ("teams", "epics", "fields", "message"),
    [
        ([], [], {"names": {"e1": "Emplois"}}, "e1 n'est pas une équipe produit active"),
        ([EMPLOIS], [], {"epic": "p1", "names": {"e1": "Emplois", "p1": "RUN"}}, "p1 n'est pas un épic actif"),
        ([notion_page("e1", "Prescription")], [], {"names": {"e1": "Emplois"}}, "ne s'appelle pas « Emplois »"),
        ([EMPLOIS], [], {}, "nom non fourni"),
        (
            [EMPLOIS],
            [notion_page("p1", "RUN", teams=("autre",))],
            {"epic": "p1", "names": {"e1": "Emplois", "p1": "RUN"}},
            "aucune des équipes",
        ),
    ],
)
def test_dod_4_check_relations_refuses(mocker, teams, epics, fields, message):
    mocker.patch.object(creation.backlog, "active_teams", return_value=teams)
    mocker.patch.object(creation.backlog, "active_epics", return_value=epics)
    with pytest.raises(ValueError, match=message):
        creation.check_relations(ticket(**fields), SCHEMA)


def test_dod_4_check_relations_accepts_active_pages_of_the_schema_databases(mocker):
    teams = mocker.patch.object(creation.backlog, "active_teams", return_value=[EMPLOIS])
    epics = mocker.patch.object(creation.backlog, "active_epics", return_value=[RUN])
    creation.check_relations(ticket(epic="p1", names={"e1": "Emplois", "p1": "RUN"}), SCHEMA)
    teams.assert_called_once_with("te-ams")
    epics.assert_called_once_with("e-pics")


def test_check_relations_without_epic_does_not_read_epics(mocker):
    mocker.patch.object(creation.backlog, "active_teams", return_value=[EMPLOIS])
    epics = mocker.patch.object(creation.backlog, "active_epics")
    creation.check_relations(ticket(names={"e1": "Emplois"}), SCHEMA)
    epics.assert_not_called()


MARKDOWN_REFUSALS = [
    ("x" * 2000, "2000 caractères ou plus"),
    ("| A | B |\n|---|---|\n| court | " + "c" * 2000 + " |", "cellule ou bloc de code de 2000"),
    ("a" * 1500 + "\n" + "b" * 1500, "2000 caractères ou plus"),
    ("```\n" + "\n".join("c" * 50 for _ in range(60)) + "\n```", "2000 caractères ou plus"),
    ("\n".join(f"- point {i}" for i in range(101)), "Ticket trop long"),
    ("voir [lien](javascript:alert)", "Lien refusé"),
    ("voir [lien](/relatif)", "Lien refusé"),
    ("voir [x](javascript:x y)", "Lien refusé"),
    ("voir [x]( javascript:x)", "Lien refusé"),
    ("\n# Un titre\n\nTexte", "le titre ne va pas dans le corps"),
]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        *[({"body": markdown}, message) for markdown, message in MARKDOWN_REFUSALS],
        ({"title": "t" * 2000}, "Titre refusé : 2000 caractères ou plus"),
        ({"figma": "https://exemple.fr/design"}, "lien Figma"),
        ({"figma": "https://evil.example/?u=figma.com/design/AbCdEfGhIjKlMnOpQrStUv"}, "lien Figma"),
    ],
)
def test_dod_4_check_body_refuses_before_any_request(mocker, fields, message):
    call = mocker.patch("lib.notion.notion_request")
    with pytest.raises(ValueError, match=message):
        creation.create_ticket(ticket(**fields))
    call.assert_not_called()


@pytest.mark.parametrize("url", [FIGMA, "https://figma.com/design/AbCdEfGhIjKlMnOpQrStUv/Maquette?node-id=1-2"])
def test_check_body_accepts_figma_links_with_or_without_www(url):
    assert creation.check_body(ticket(figma=url)) is None


def test_dod_4_check_body_accepts_http_links_and_short_lines():
    assert (
        creation.check_body(ticket(body="voir [a](https://x.fr/a) et [b](http://x.fr)\n\n" + "y" * 1999, figma=FIGMA))
        is None
    )


@pytest.mark.parametrize(("count", "refused"), [(99, False), (100, True)])
def test_dod_4_check_body_keeps_room_for_the_marker_under_100_blocks(count, refused):
    body = "\n\n".join(f"Paragraphe {i}" for i in range(count))
    if refused:
        with pytest.raises(ValueError, match="Ticket trop long : 100 blocs, 99 au plus"):
            creation.check_body(ticket(body=body))
    else:
        creation.check_body(ticket(body=body))


@pytest.mark.parametrize(("markdown", "message"), MARKDOWN_REFUSALS)
def test_check_markdown_refuses_what_check_body_refuses(markdown, message):
    with pytest.raises(ValueError, match=message):
        creation.check_markdown(markdown)


def test_check_markdown_returns_the_blocks_it_checked():
    assert creation.check_markdown("## Contexte\n\n- un\n- deux") == notion_blocks("## Contexte\n\n- un\n- deux")


def test_dod_4_create_ticket_sends_a_single_creation(mocker):
    mocker.patch.object(creation.backlog, "backlog_schema", return_value=SCHEMA)
    mocker.patch.object(creation.config, "NOTION_BACKLOG_DB", "backlog")
    mocker.patch.object(creation, "autometa_emoji", return_value=None)
    verification = mocker.patch.object(creation, "check_relations")
    mocker.patch("lib.notion.query_database", return_value=[])
    mocker.patch("lib.notion.markdown_to_blocks", return_value=[paragraph(str(i)) for i in range(3)])
    call = mocker.patch("lib.notion.notion_request", return_value={"id": "p", "url": "https://notion/p"})
    assert creation.create_ticket(ticket()) == ("p", "https://notion/p")
    call.assert_called_once()
    assert call.call_args.args[:2] == ("POST", "pages")
    assert call.call_args.args[2]["parent"] == {"database_id": "backlog"}
    assert len(call.call_args.args[2]["children"]) == 3
    verification.assert_called_once()


def test_dod_4_create_ticket_writes_nothing_when_checks_fail(mocker):
    mocker.patch.object(creation.backlog, "backlog_schema", return_value=SCHEMA)
    mocker.patch.object(creation, "check_relations", side_effect=ValueError("Relation refusée"))
    call = mocker.patch("lib.notion.notion_request")
    with pytest.raises(ValueError, match="Relation refusée"):
        creation.create_ticket(ticket())
    call.assert_not_called()


def test_prepare_returns_the_real_payload_with_the_marker_without_writing(mocker):
    mocker.patch.object(creation.backlog, "backlog_schema", return_value=SCHEMA)
    mocker.patch.object(creation.config, "NOTION_BACKLOG_DB", "backlog")
    mocker.patch.object(creation, "autometa_emoji", return_value="emoji-1")
    mocker.patch.object(creation, "check_relations")
    mocker.patch("lib.notion.query_database", return_value=[])
    call = mocker.patch("lib.notion.notion_request")
    payload = creation.prepare(ticket(body="Texte."))
    call.assert_not_called()
    assert payload["parent"] == {"database_id": "backlog"}
    assert payload["properties"]["Nom"]["title"][0]["text"]["content"] == "Masquer les candidatures anciennes"
    assert payload["children"][0]["paragraph"]["rich_text"][0] == MENTION


def test_prepare_refuses_a_recent_ticket_with_the_same_title(mocker):
    mocker.patch.object(creation.backlog, "backlog_schema", return_value=SCHEMA)
    mocker.patch.object(creation.config, "NOTION_BACKLOG_DB", "backlog")
    mocker.patch.object(creation, "autometa_emoji", return_value=None)
    mocker.patch.object(creation, "check_relations")
    query = mocker.patch("lib.notion.query_database", return_value=[{"url": "https://notion/deja"}])
    call = mocker.patch("lib.notion.notion_request")
    with pytest.raises(ValueError, match="vient d'être créé : https://notion/deja"):
        creation.prepare(ticket())
    call.assert_not_called()
    assert query.call_args.args[0] == "backlog"
    filters = query.call_args.kwargs["filter"]["and"]
    assert {"property": "Nom", "title": {"equals": "Masquer les candidatures anciennes"}} in filters
    assert {"property": "Statut", "select": {"does_not_equal": "Annulé"}} in filters
    recent = next(f for f in filters if f.get("timestamp") == "created_time")
    assert len(recent["created_time"]["on_or_after"]) == len("2026-10-30T10:00:00+00:00")


def section(title, follow_up=False, block_id=None, level=3, toggle=False):
    return templates.Section(title, templates.section_key(title), block_id or title, level, toggle, follow_up, [])


PAGE = [section("🌎 Contexte et besoin*"), section("Solution"), section("💬 Espace recette", follow_up=True)]


def page_property(kind, value):
    return {"type": kind, kind: value}


def setup_template(mocker, sections=PAGE, properties=None):
    mocker.patch.object(creation.backlog, "backlog_schema", return_value=SCHEMA)
    mocker.patch.object(creation.config, "NOTION_BACKLOG_DB", "backlog")
    mocker.patch.object(creation, "check_relations")
    mocker.patch.object(creation, "autometa_emoji", return_value="emoji-1")
    mocker.patch("lib.notion.query_database", return_value=[])
    mocker.patch("lib.notion.data_sources", return_value=[{"id": "ds", "name": "Backlog"}])
    outline = mocker.patch.object(creation.backlog_templates, "outline", return_value=sections)
    page = mocker.patch("lib.notion.notion_request", return_value={"properties": properties or {}})
    return outline, page


def test_dod_6_prepare_from_template_matches_sections_by_normalized_title(mocker):
    outline, page = setup_template(mocker)
    plan = creation.prepare_from_template(
        ticket(template="p", sections={"Solution": "Masquer", "Contexte et besoin": "Texte"})
    )
    outline.assert_called_once_with("p")
    page.assert_called_once_with("GET", "pages/p", version=creation.notion.DATA_SOURCES_VERSION)
    assert [(s.key, len(blocks)) for s, blocks in plan.fills] == [("contexte et besoin", 1), ("solution", 1)]
    assert plan.fills[0][1][0]["paragraph"]["rich_text"][0] == MENTION
    assert plan.fills[1][1][0]["paragraph"]["rich_text"][0]["text"]["content"] == "Masquer"
    assert plan.properties["Nom"]["title"][0]["text"]["content"] == "Masquer les candidatures anciennes"
    assert (plan.follow_up, plan.data_source_id, plan.tail) == (["💬 Espace recette"], "ds", [])


REFUSAL_PAGE = [
    *PAGE,
    section("Contexte", block_id="c1"),
    section("📍 Contexte", block_id="c2"),
    section("Détails", level=2, toggle=True),
]


@pytest.mark.parametrize(
    ("sections", "message"),
    [
        (
            {"Inconnue": "x"},
            re.escape(
                "Rubrique inconnue : Inconnue. Rubriques : 🌎 Contexte et besoin*, Solution, Contexte, 📍 Contexte"
            ),
        ),
        ({"Espace recette": "x"}, "Rubrique de suivi, laissée vide : Espace recette"),
        ({"Contexte": "x"}, "Rubrique ambiguë : Contexte"),
        ({"Solution": "# Titre"}, "le titre ne va pas dans le corps"),
        ({"Solution": "[lien](/relatif)"}, "Lien refusé"),
        ({"Solution": "x", "solution": "y"}, "Rubrique en double : solution"),
        ({"Solution": "x\n\n### Sous-titre"}, "Pas de titre dans la rubrique Solution : utiliser du gras ou une liste"),
        ({"Détails": "## Même niveau"}, "Pas de titre dans la rubrique Détails : utiliser du gras ou une liste"),
        ({"Détails": "x\n\n# Plus haut"}, "Pas de titre dans la rubrique Détails"),
        ({"Solution": ""}, "Rubrique vide : Solution, la retirer du brouillon"),
        ({"Solution": " \n\t"}, "Rubrique vide : Solution, la retirer du brouillon"),
    ],
)
def test_dod_3_prepare_from_template_refuses(mocker, sections, message):
    setup_template(mocker, sections=REFUSAL_PAGE)
    with pytest.raises(ValueError, match=message):
        creation.prepare_from_template(ticket(template="p", sections=sections))


def test_dod_3_toggle_section_accepts_deeper_headings(mocker):
    setup_template(mocker, sections=REFUSAL_PAGE)
    plan = creation.prepare_from_template(ticket(template="p", sections={"Détails": "### Plus bas\n\nx"}))
    assert [b["type"] for b in plan.fills[0][1]] == ["paragraph", "heading_3", "paragraph"]


@pytest.mark.parametrize(
    ("tail", "refused"),
    [
        ("## À trancher\n- Délai ?\n\n## Pistes techniques évoquées\n- Index\n\n## Sources\n- Atelier", False),
        ("## Sources  \n- Atelier", False),
        ("  ## Sources\n- Atelier", True),
        ("", False),
        ("## Questions\n- Délai ?", True),
        ("### À trancher\n- Délai ?", True),
        ("- Délai ?\n\n## À trancher", True),
        ("## À trancher\n- Délai ?\n\n#### Détail", True),
    ],
)
def test_dod_3_tail_accepts_only_the_three_headings(mocker, tail, refused):
    setup_template(mocker)
    draft = ticket(template="p", sections={"Solution": "Masquer"}, tail=tail)
    if refused:
        message = "Fin de ticket refusée : ses titres sont ## À trancher, ## Pistes techniques évoquées, ## Sources"
        with pytest.raises(ValueError, match=message):
            creation.prepare_from_template(draft)
    else:
        assert creation.prepare_from_template(draft).tail == creation.notion.markdown_to_blocks(tail)


def test_dod_6_prepare_from_template_writes_nothing(mocker):
    mocker.patch.object(creation.backlog, "backlog_schema", return_value=SCHEMA)
    mocker.patch.object(creation.config, "NOTION_BACKLOG_DB", "backlog")
    mocker.patch.object(creation, "check_relations")
    heading = {"type": "heading_3", "heading_3": {"rich_text": [{"plain_text": "Besoin"}], "is_toggleable": False}}
    answers = {
        "blocks/p/children?page_size=100": {"results": [{"id": "h1", "has_children": False, **heading}]},
        "pages/p": {"properties": {}},
        "databases/backlog": {"data_sources": [{"id": "ds", "name": "Backlog"}]},
        "custom_emojis?name=autometa": {"results": []},
        "databases/backlog/query": {"results": []},
    }
    request = mocker.patch(
        "lib.notion.notion_request", side_effect=lambda method, endpoint, payload=None, version=None: answers[endpoint]
    )
    plan = creation.prepare_from_template(ticket(template="p", sections={"Besoin": "Texte"}))
    assert plan.data_source_id == "ds"
    calls = [c.args[:2] for c in request.call_args_list]
    assert ("POST", "databases/backlog/query") in calls
    assert all(
        method == "GET" or (method, endpoint) == ("POST", "databases/backlog/query") for method, endpoint in calls
    )


def test_dod_5_presets_keep_only_the_non_empty_properties_the_page_poses(mocker):
    properties = {
        "Statut": page_property("select", {"name": "Métier"}),
        "Type": page_property("multi_select", [{"name": "Bug"}]),
        "Label": page_property("multi_select", []),
        "Figma": page_property("url", None),
        "Documentation à maj": page_property("checkbox", False),
        "Créé le": page_property("created_time", "2026-12-01T10:00:00.000Z"),
        "Identifiant": page_property("unique_id", {"prefix": "TCK", "number": 7}),
    }
    setup_template(mocker, properties=properties)
    plan = creation.prepare_from_template(
        ticket(template="p", sections={"Solution": "Masquer"}, is_backlog_template=True)
    )
    assert plan.presets == {"Statut": "Métier", "Type": ["Bug"]}


ORDINARY_PROPERTIES = {
    "Nom": page_property("title", [{"plain_text": "Ticket exemplaire"}]),
    "Statut": page_property("select", {"name": "Métier"}),
    "Priorité": page_property("select", {"name": "Haute"}),
    "Phase": page_property("status", {"name": "En cours"}),
    "Label ": page_property("multi_select", [{"name": "Urgent"}]),
    "POM": page_property("people", [{"id": "u9", "name": "Quelqu'un"}]),
    "Epic - feuille de route": page_property("relation", [{"id": "p9"}]),
    "Note": page_property("rich_text", [{"plain_text": "Ancienne note"}]),
    "Estimation": page_property("number", 0),
    "Période": page_property("date", {"start": "2026-01-05"}),
    "Figma": page_property("url", "https://www.figma.com/design/x"),
    "Contact": page_property("email", "equipe@exemple.fr"),
    "Téléphone": page_property("phone_number", "0100000000"),
    "Documentation à maj": page_property("checkbox", True),
    "Vide": page_property("multi_select", []),
    "Créé le": page_property("created_time", "2026-12-01T10:00:00.000Z"),
    "Identifiant": page_property("unique_id", {"prefix": "TCK", "number": 7}),
    "Avancement": page_property("formula", {"type": "number", "number": 1}),
}


def test_dod_5_an_ordinary_page_gives_none_of_its_properties_and_skips_those_the_backlog_lacks(mocker):
    setup_template(mocker, properties=ORDINARY_PROPERTIES)
    plan = creation.prepare_from_template(ticket(template="p", sections={"Solution": "Masquer"}))
    assert {
        name: value for name, value in plan.properties.items() if name not in creation.prepare(ticket())["properties"]
    } == {
        "Label ": {"multi_select": []},
        "POM": {"people": []},
        "Epic - feuille de route": {"relation": []},
        "Note": {"rich_text": []},
        "Estimation": {"number": None},
        "Période": {"date": None},
        "Figma": {"url": None},
        "Contact": {"email": None},
        "Téléphone": {"phone_number": None},
        "Documentation à maj": {"checkbox": False},
    }
    assert plan.properties["Statut"] == {"select": {"name": "Cadrage"}}
    assert "Nom" not in plan.presets


def test_dod_5_a_backlog_template_keeps_its_properties(mocker):
    setup_template(mocker, properties=ORDINARY_PROPERTIES)
    plan = creation.prepare_from_template(
        ticket(template="p", sections={"Solution": "Masquer"}, is_backlog_template=True)
    )
    assert plan.properties == creation.prepare(ticket())["properties"]


def test_dod_8_prepare_from_template_and_prepare_send_the_same_properties(mocker):
    setup_template(mocker)
    plan = creation.prepare_from_template(ticket(template="p", sections={"Solution": "Masquer"}))
    assert plan.properties == creation.prepare(ticket())["properties"]


def block(id_, kind, text="", has_children=False, **fields):
    rich_text = [{"plain_text": text}] if text else []
    return {"id": id_, "type": kind, "has_children": has_children, kind: {"rich_text": rich_text, **fields}}


def heading(id_, text, level=3, toggle=False):
    return block(id_, f"heading_{level}", text, has_children=toggle, is_toggleable=toggle)


def fake_notion(mocker, pages, fail=None):
    """Notion en mémoire : sert les enfants des blocs, enregistre les écritures et échoue sur l'endpoint `fail`."""
    writes = []

    def answer(method, endpoint, payload=None, version=creation.notion.API_VERSION):
        if method == "GET":
            return {"results": pages.get(endpoint.split("/")[1], [])}
        writes.append((method, endpoint, payload, version))
        if endpoint == fail:
            raise httpx.HTTPStatusError(
                "500", request=httpx.Request(method, "https://notion"), response=httpx.Response(500)
            )
        return {"id": "new", "url": "https://notion/new"} if endpoint == "pages" else {}

    mocker.patch("lib.notion.notion_request", side_effect=answer)
    mocker.patch.object(creation.time, "sleep")
    return writes


def setup_creation(mocker, fills, tail=(), properties=None):
    plan = creation.Plan(
        properties={"Nom": {"title": [{"text": {"content": "Masquer"}}]}, **(properties or {})},
        fills=[(section(title), paragraphs) for title, paragraphs in fills.items()],
        tail=list(tail),
        presets={},
        follow_up=[],
        data_source_id="ds",
    )
    return mocker.patch.object(creation, "prepare_from_template", return_value=plan)


FILLED = [paragraph("Masquer après 2 ans")]


def test_dod_2_create_from_template_sends_the_page_as_template(mocker):
    prepare = setup_creation(mocker, {"Solution": FILLED})
    writes = fake_notion(mocker, {"new": [heading("h1", "Solution")]})
    draft = ticket(template="p", sections={"Solution": "Masquer"}, is_backlog_template=True)
    assert creation.create_from_template(draft) == ("new", "https://notion/new")
    prepare.assert_called_once_with(draft)
    assert writes[0] == (
        "POST",
        "pages",
        {
            "parent": {"type": "data_source_id", "data_source_id": "ds"},
            "properties": {"Nom": {"title": [{"text": {"content": "Masquer"}}]}},
            "template": {"type": "template_id", "template_id": "p"},
        },
        creation.notion.DATA_SOURCES_VERSION,
    )
    assert {version for *_, version in writes} == {creation.notion.DATA_SOURCES_VERSION}


def create(mocker, pages, fills, backlog_template=True, tail=(), fail=None):
    setup_creation(mocker, fills, tail)
    writes = fake_notion(mocker, pages, fail)
    creation.create_from_template(ticket(template="p", is_backlog_template=backlog_template))
    return [w[:3] for w in writes[1:]]


@pytest.mark.parametrize(
    ("text", "cleared"),
    [("", []), ("\n\n\n", [("PATCH", "blocks/c1", {"callout": {"rich_text": []}})])],
)
def test_dod_3_fills_an_empty_callout_under_the_heading(mocker, text, cleared):
    page = [
        heading("h1", "🌎 Contexte et besoin*"),
        block("c1", "callout", text),
        block("aide", "paragraph", "Décrire"),
    ]
    assert create(mocker, {"new": page}, {"🌎 Contexte et besoin*": FILLED}) == [
        *cleared,
        ("PATCH", "blocks/c1/children", {"children": FILLED}),
        ("DELETE", "blocks/aide", None),
    ]


def test_dod_3_a_callout_holding_a_checklist_is_not_the_box_to_fill(mocker):
    page = [heading("h1", "Solution"), block("c1", "callout", has_children=True)]
    pages = {"new": page, "c1": [block("t1", "to_do", "Maquette validée", checked=False)]}
    assert create(mocker, pages, {"Solution": FILLED}) == [
        (
            "PATCH",
            "blocks/new/children",
            {"children": FILLED, "position": {"type": "after_block", "after_block": {"id": "h1"}}},
        )
    ]


def test_dod_3_two_sections_with_the_same_title_fill_the_first_only(mocker):
    page = [heading("h1", "Solution"), heading("h2", "Solution"), block("aide", "paragraph", "Décrire")]
    assert create(mocker, {"new": page}, {"Solution": FILLED}) == [
        (
            "PATCH",
            "blocks/new/children",
            {"children": FILLED, "position": {"type": "after_block", "after_block": {"id": "h1"}}},
        )
    ]


def test_dod_3_inserts_after_a_flat_heading_and_removes_the_help_text(mocker):
    page = [
        heading("h1", "Solution"),
        block("aide", "paragraph", "Décrire la solution"),
        block("t1", "to_do", "Maquette validée", checked=False),
        block("c1", "callout", "Critères", has_children=True),
        block("c2", "callout", "Conseil"),
        heading("h2", "Contexte"),
        block("aide2", "paragraph", "Décrire le contexte"),
    ]
    pages = {"new": page, "c1": [block("t2", "to_do", "Testé", checked=False)]}
    assert create(mocker, pages, {"Solution": FILLED}) == [
        (
            "PATCH",
            "blocks/new/children",
            {"children": FILLED, "position": {"type": "after_block", "after_block": {"id": "h1"}}},
        ),
        ("DELETE", "blocks/aide", None),
        ("DELETE", "blocks/c2", None),
    ]


def test_dod_3_appends_inside_a_toggle_heading(mocker):
    pages = {"new": [heading("h1", "Détails", level=2, toggle=True)], "h1": [block("aide", "paragraph", "Préciser")]}
    assert create(mocker, pages, {"Détails": FILLED}) == [
        ("PATCH", "blocks/h1/children", {"children": FILLED}),
        ("DELETE", "blocks/aide", None),
    ]


def test_dod_3_never_touches_follow_up_sections(mocker):
    page = [
        heading("h1", "Solution"),
        heading("h2", "💬 Espace recette"),
        block("v1", "child_database", title="Recette"),
        block("note", "paragraph", "Noter les retours"),
        block("t1", "to_do", "Recetté", checked=True),
        heading("h3", "Contexte"),
        block("aide", "paragraph", "Décrire le contexte"),
    ]
    assert create(mocker, {"new": page}, {"Solution": FILLED}) == [
        (
            "PATCH",
            "blocks/new/children",
            {"children": FILLED, "position": {"type": "after_block", "after_block": {"id": "h1"}}},
        )
    ]


def test_dod_4_ordinary_page_is_emptied_but_keeps_headings_todos_and_linked_views(mocker):
    page = [
        block("intro", "paragraph", "Ticket exemplaire"),
        heading("h1", "Solution"),
        block("ancien", "paragraph", "Ancienne solution"),
        block("t1", "to_do", "Maquette validée", checked=True),
        heading("h2", "Contexte"),
        block("c1", "callout", "Critères", has_children=True),
        block("ancien2", "paragraph", "Ancien contexte"),
        heading("h3", "Détails", toggle=True),
        heading("h4", "📆 Espace réunions"),
        block("v1", "unsupported"),
        block("note", "paragraph", "Compte rendu du 3 mars"),
        heading("r1", "Recette", level=1, toggle=True),
    ]
    pages = {
        "new": page,
        "c1": [block("t2", "to_do", "Testé", checked=True), block("t3", "to_do", "Relu", checked=False)],
        "h3": [heading("h5", "Cas limites", level=3, toggle=True), block("ancien3", "paragraph", "Détail")],
        "h5": [
            block("t4", "to_do", "Vérifié", checked=True),
            block("recette", "paragraph", "Recetté le 3 mars"),
            block("tg", "toggle", "Étapes", has_children=True),
        ],
        "tg": [block("t5", "to_do", "Ouvert", checked=True), block("etape", "bulleted_list_item", "Ouvrir", True)],
        "etape": [block("sous", "paragraph", "Détail")],
        "r1": [heading("r2", "À traiter", level=2, toggle=True)],
        "r2": [heading("r3", "Bug ancien n°1"), block("bug", "paragraph", "Le bouton ne répond pas")],
    }
    uncheck = {"to_do": {"checked": False}}
    assert create(mocker, pages, {"Solution": FILLED}, backlog_template=False) == [
        ("DELETE", "blocks/intro", None),
        (
            "PATCH",
            "blocks/new/children",
            {"children": FILLED, "position": {"type": "after_block", "after_block": {"id": "h1"}}},
        ),
        ("DELETE", "blocks/ancien", None),
        ("PATCH", "blocks/t1", uncheck),
        ("PATCH", "blocks/t2", uncheck),
        ("DELETE", "blocks/ancien2", None),
        ("PATCH", "blocks/t4", uncheck),
        ("DELETE", "blocks/recette", None),
        ("PATCH", "blocks/t5", uncheck),
        ("DELETE", "blocks/etape", None),
        ("DELETE", "blocks/ancien3", None),
        ("DELETE", "blocks/note", None),
        ("DELETE", "blocks/r3", None),
        ("DELETE", "blocks/bug", None),
    ]


EMPTIED = {"Estimation": {"select": None}, "Date MEP": {"date": None}, "Label ": {"multi_select": []}}


def test_dod_4_emptied_properties_are_cleared_once_the_page_is_applied(mocker):
    setup_creation(mocker, {"Solution": FILLED}, properties=EMPTIED)
    writes = fake_notion(mocker, {"new": [heading("h1", "Solution")]})
    creation.create_from_template(ticket(template="p", is_backlog_template=False))
    assert writes[-1][:3] == ("PATCH", "pages/new", {"properties": EMPTIED})


def test_dod_4_ordinary_page_empties_the_callout_it_fills(mocker):
    pages = {
        "new": [heading("h1", "Solution"), block("c1", "callout", has_children=True)],
        "c1": [block("ancien", "paragraph", "Ancienne solution")],
    }
    assert create(mocker, pages, {"Solution": FILLED}, backlog_template=False) == [
        ("PATCH", "blocks/c1/children", {"children": FILLED}),
        ("DELETE", "blocks/ancien", None),
    ]


def test_dod_4_ordinary_page_drops_the_old_ticket_tail(mocker):
    page = [
        heading("h1", "Solution"),
        heading("s1", "À trancher", level=2),
        block("q", "bulleted_list_item", "Ancienne question"),
        heading("s2", "Sources", level=2),
        block("src", "bulleted_list_item", "Ancienne source"),
    ]
    tail = notion_blocks("## Sources\n- Atelier")
    writes = create(mocker, {"new": page}, {"Solution": FILLED}, backlog_template=False, tail=tail)
    assert writes[1:] == [
        ("DELETE", "blocks/s1", None),
        ("DELETE", "blocks/q", None),
        ("DELETE", "blocks/s2", None),
        ("DELETE", "blocks/src", None),
        ("PATCH", "blocks/new/children", {"children": tail}),
    ]


def test_dod_7_failed_clearing_lists_the_properties_to_empty(mocker):
    setup_creation(mocker, {"Solution": FILLED}, properties=EMPTIED)
    fake_notion(mocker, {"new": [heading("h1", "Solution")]}, fail="pages/new")
    with pytest.raises(creation.PartialTicket) as raised:
        creation.create_from_template(ticket(template="p", is_backlog_template=False))
    assert raised.value.missing == [creation.CLEARED]


def test_applied_blocks_waits_until_two_reads_agree(mocker):
    reads = [[], [heading("h1", "Solution")], [heading("h1", "Solution"), block("c1", "callout")]]
    children = mocker.patch.object(creation.backlog_templates, "children", side_effect=[*reads, reads[-1], reads[-1]])
    sleep = mocker.patch.object(creation.time, "sleep")
    assert creation.applied_blocks("new") == reads[-1]
    assert (children.call_count, sleep.call_count) == (4, 3)


def test_applied_blocks_gives_the_last_read_when_the_page_keeps_changing(mocker):
    reads = [[block(f"b{n}", "paragraph")] * n for n in range(10)]
    mocker.patch.object(creation.backlog_templates, "children", side_effect=reads)
    mocker.patch.object(creation.time, "sleep")
    assert creation.applied_blocks("new") == reads[-1]


def test_dod_3_tail_goes_at_the_end_of_the_page(mocker):
    tail = notion_blocks("## Sources\n- Atelier")
    writes = create(mocker, {"new": [heading("h1", "Solution")]}, {"Solution": FILLED}, tail=tail)
    assert writes[-1] == ("PATCH", "blocks/new/children", {"children": tail})


def test_dod_7_template_not_applied_gives_the_link_without_a_second_creation(mocker):
    setup_creation(mocker, {"Contexte": FILLED, "Solution": FILLED}, tail=notion_blocks("## Sources\n- Atelier"))
    writes = fake_notion(mocker, {})
    with pytest.raises(creation.PartialTicket) as raised:
        creation.create_from_template(ticket(template="p", is_backlog_template=True))
    assert (raised.value.url, raised.value.missing) == (
        "https://notion/new",
        ["modèle non appliqué", "Contexte", "Solution", "fin de ticket"],
    )
    assert [w[:2] for w in writes] == [("POST", "pages")]
    assert creation.notion.notion_request.call_count == 11


@pytest.mark.parametrize(
    ("fail", "missing"),
    [
        ("blocks/c1/children", ["Contexte", "Solution", "fin de ticket"]),
        ("blocks/aide", ["Solution", "fin de ticket"]),
        ("blocks/new/children", ["Solution", "fin de ticket"]),
        (None, ["Absente"]),
    ],
)
def test_dod_7_error_while_filling_keeps_the_link_and_the_unwritten_sections(mocker, fail, missing):
    page = [
        heading("h1", "Contexte"),
        block("c1", "callout"),
        block("aide", "paragraph", "Aide"),
        heading("h2", "Solution"),
    ]
    fills = (
        {"Contexte": FILLED, "Solution": FILLED, "Absente": FILLED}
        if fail is None
        else {"Contexte": FILLED, "Solution": FILLED}
    )
    setup_creation(mocker, fills, tail=notion_blocks("## Sources\n- Atelier") if fail else ())
    writes = fake_notion(mocker, {"new": page}, fail)
    with pytest.raises(creation.PartialTicket) as raised:
        creation.create_from_template(ticket(template="p", is_backlog_template=True))
    assert (raised.value.url, raised.value.missing) == ("https://notion/new", missing)
    assert [w[:2] for w in writes].count(("POST", "pages")) == 1


def test_dod_7_unreadable_page_after_creation_gives_the_link(mocker):
    setup_creation(mocker, {"Solution": FILLED})
    writes = fake_notion(mocker, {"new": [block("intro", "paragraph", "Sans titre")]})
    with pytest.raises(creation.PartialTicket) as raised:
        creation.create_from_template(ticket(template="p", is_backlog_template=True))
    assert (raised.value.url, raised.value.missing) == ("https://notion/new", ["Solution"])
    assert [w[:2] for w in writes] == [("POST", "pages")]
