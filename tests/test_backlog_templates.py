from itertools import count

import httpx
import pytest

from lib import backlog_templates as templates
from lib import notion

ids = count()


def block(kind, text="", children=(), toggle=False):
    data = {"rich_text": [{"plain_text": text}] if text else []}
    if kind.startswith("heading_"):
        data["is_toggleable"] = toggle
    return {"id": f"b{next(ids)}", "type": kind, "has_children": bool(children), kind: data, "kids": list(children)}


def serve(mocker, *page):
    tree = {"p": list(page)}
    pending = list(page)
    while pending:
        current = pending.pop()
        tree[current["id"]] = current["kids"]
        pending.extend(current["kids"])

    def answer(method, endpoint, payload=None, version=notion.API_VERSION):
        assert (method, version) == ("GET", notion.DATA_SOURCES_VERSION)
        return {"results": tree[endpoint.split("/")[1]], "has_more": False}

    return mocker.patch("lib.notion.notion_request", side_effect=answer)


def test_dod_1_outline_reads_flat_and_toggle_sections(mocker):
    serve(
        mocker,
        block("to_do", "Relu par l'équipe"),
        block("heading_3", "🌎 Contexte et  besoin*"),
        block("callout"),
        block("heading_3", "💬 Espace réunions", [block("child_database")], toggle=True),
    )
    sections = templates.outline("p")
    assert [s.key for s in sections] == ["contexte et besoin", "espace reunions"]
    assert [s.follow_up for s in sections] == [False, True]
    assert [(s.level, s.toggle, [b["type"] for b in s.blocks]) for s in sections] == [
        (3, False, ["callout"]),
        (3, True, ["child_database"]),
    ]


def test_dod_1_flat_sections_do_not_overlap(mocker):
    serve(
        mocker,
        block("heading_2", "Suivi"),
        block("paragraph", "Décrire le suivi"),
        block("heading_3", "Recette"),
        block("child_database"),
    )
    sections = templates.outline("p")
    assert [(s.title, s.follow_up, [notion.extract_block_text(b) for b in s.blocks]) for s in sections] == [
        ("Suivi", False, ["Décrire le suivi"]),
        ("Recette", True, [""]),
    ]


def test_heading_nested_in_a_toggle_heading_is_not_a_section(mocker):
    serve(mocker, block("heading_2", "Besoin", [block("heading_3", "Détail"), block("paragraph", "x")], toggle=True))
    assert [s.title for s in templates.outline("p")] == ["Besoin"]


@pytest.mark.parametrize("title", ["Recette", "🕹 Espace Recette", "Démo", "Retest OK"])
def test_dod_1_follow_up_sections_by_title(mocker, title):
    serve(mocker, block("heading_3", title), block("paragraph", "À remplir"))
    assert templates.outline("p")[0].follow_up


@pytest.mark.parametrize(
    "content",
    [
        block("unsupported"),
        block("child_database"),
        block("callout", "Vue liée", [block("unsupported")]),
    ],
)
def test_dod_1_section_with_unsupported_block_is_follow_up(mocker, content):
    serve(mocker, block("heading_3", "Suivi"), content)
    assert templates.outline("p")[0].follow_up


def test_section_with_ordinary_nested_blocks_is_not_follow_up(mocker):
    serve(mocker, block("heading_3", "Besoin"), block("callout", "Aide", [block("paragraph", "Exemple")]))
    assert not templates.outline("p")[0].follow_up


def button():
    return {**block("unsupported"), "unsupported": {"block_type": "button"}}


@pytest.mark.parametrize("content", [[block("callout"), button()], [block("callout", "Aide", [button()])]])
def test_dod_1_section_with_a_template_button_is_fillable(mocker, content):
    serve(mocker, block("heading_1", "Intention"), *content)
    assert not templates.outline("p")[0].follow_up


def test_outline_refuses_a_page_without_headings(mocker):
    serve(mocker, block("paragraph", "Texte libre"))
    with pytest.raises(
        ValueError, match="La page n'a aucun titre de rubrique : impossible de s'en servir comme modèle"
    ):
        templates.outline("p")


@pytest.mark.parametrize(("status", "expected"), [(404, ValueError), (500, httpx.HTTPStatusError)])
def test_outline_explains_a_page_not_shared_with_the_integration(mocker, status, expected):
    request = httpx.Request("GET", "https://api.notion.com/v1/blocks/p/children")
    error = httpx.HTTPStatusError("échec", request=request, response=httpx.Response(status, request=request))
    mocker.patch("lib.notion.notion_request", side_effect=error)
    with pytest.raises(expected) as raised:
        templates.outline("p")
    if expected is ValueError:
        assert str(raised.value) == (
            "Page illisible par Autometa : la partager avec l'intégration (••• → Connexions → Autometa)"
        )


def test_format_outline_marks_follow_up_and_shows_the_help_text():
    long_help = "Décrire " + "le besoin " * 30
    sections = [
        templates.Section("Besoin", "besoin", "b1", 3, False, False, [block("paragraph", long_help)]),
        templates.Section("Recette", "recette", "b2", 3, True, True, [block("to_do", "Recetté")]),
        templates.Section("Vide", "vide", "b3", 2, False, False, []),
    ]
    assert templates.format_outline(sections).split("\n") == [
        f"- Besoin : {long_help[:160]}",
        "- Recette (suivi : ne pas remplir) : Recetté",
        "- Vide",
    ]
