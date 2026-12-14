import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from lib.query import QueryResult
from lib.zendesk import ZendeskError
from skills.verify_prescriber_authorization.scripts import establishment


def unite(siret="13000548100010", etat="A", nature="9220", sigle=None, **complements):
    return {
        "nom_complet": "ASSOCIATION EXEMPLE",
        "sigle": sigle,
        "activite_principale": "88.99B",
        "nature_juridique": nature,
        "date_creation": "2001-05-04",
        "nombre_etablissements_ouverts": 2,
        "complements": complements,
        "siege": {"siret": siret},
        "matching_etablissements": [
            {
                "siret": siret,
                "etat_administratif": etat,
                "est_siege": False,
                "date_creation": "2026-11-24",
                "activite_principale": "88.99B",
                "adresse": "1 RUE EXEMPLE 69001 LYON",
                "libelle_commune": "LYON",
                "code_postal": "69001",
                "commune": "69381",
                "liste_enseignes": None,
            }
        ],
    }


def response(*results, status=200):
    request = httpx.Request("GET", establishment.API)
    return httpx.Response(status, json={"results": list(results)}, request=request)


def answer(mocker, *responses, finess_rows=()):
    mocker.patch.object(establishment.finess, "lookup", return_value=list(finess_rows))
    return mocker.patch.object(establishment.httpx, "get", side_effect=list(responses))


def test_facts_lists_the_facts_of_the_matching_establishment(mocker):
    get = answer(mocker, response(unite(sigle="AE", est_association=True, est_finess=True, est_siae=False)))
    assert establishment.facts("130 005 481 00010").splitlines() == [
        "Nom : ASSOCIATION EXEMPLE (AE)",
        "Enseignes : aucune",
        "SIRET 13000548100010 : ouvert, établissement secondaire, créé le 2026-11-24",
        "Unité légale : créée le 2001-05-04, 2 établissement(s) ouvert(s)",
        "Commune : LYON (69001, INSEE 69381)",
        "Adresse : 1 RUE EXEMPLE 69001 LYON",
        "Activité (NAF) : établissement 88.99B, unité légale 88.99B",
        "Forme juridique : 9220 Association déclarée",
        "Indicateurs : association, FINESS",
        "FINESS de l'établissement : aucun",
        "FINESS des autres établissements du SIREN : aucun",
        "Fiche : https://annuaire-entreprises.data.gouv.fr/etablissement/13000548100010",
    ]
    assert get.call_args.kwargs == {"params": {"q": "13000548100010"}, "timeout": 5}


@pytest.mark.parametrize(
    ("unite_", "line"),
    [
        (unite(etat="F"), "SIRET 13000548100010 : fermé, établissement secondaire, créé le 2026-11-24"),
        (unite(sigle="EXEMPLE"), "Nom : ASSOCIATION EXEMPLE"),
        (unite(nature="5710"), "Forme juridique : 5710 SAS, société par actions simplifiée"),
        (unite(nature="0001"), "Forme juridique : 0001 (libellé à chercher)"),
        (
            unite(nature="7113"),
            "Repère : PJJ et SPIP s'inscrivent avec le SIRET de leur service territorial (7172), pas du ministère.",
        ),
    ],
)
def test_facts_renders_each_fact(mocker, unite_, line):
    answer(mocker, response(unite_))
    assert line in establishment.facts("13000548100010").splitlines()


def test_facts_names_the_finess_categories_of_the_siret_and_its_siren(mocker):
    rows = [
        {"siret": "13000548100010", "categorie": "CADA", "raison_sociale": "CADA EXEMPLE", "commune": "69001 LYON"},
        {"siret": "13000548100028", "categorie": "CHRS", "raison_sociale": "CHRS EXEMPLE", "commune": "69002 LYON"},
    ]
    answer(mocker, response(unite()), finess_rows=rows)
    lines = establishment.facts("13000548100010").splitlines()
    assert "FINESS de l'établissement : CADA — CADA EXEMPLE (69001 LYON, SIRET 13000548100010)" in lines
    assert "FINESS des autres établissements du SIREN : CHRS — CHRS EXEMPLE (69002 LYON, SIRET 13000548100028)" in lines
    establishment.finess.lookup.assert_called_once_with("13000548100010")


@pytest.mark.parametrize(
    ("ccas", "line"),
    [
        (
            [unite(siret="26691006600916")],
            "CCAS ou CIAS ouvert dans la commune : ASSOCIATION EXEMPLE — SIRET 26691006600916",
        ),
        ([], "CCAS ou CIAS ouvert dans la commune : aucun"),
    ],
)
def test_facts_looks_for_the_ccas_of_a_commune(mocker, ccas, line):
    get = answer(mocker, response(unite(nature="7210")), response(*ccas))
    assert line in establishment.facts("13000548100010").splitlines()
    assert get.call_args.kwargs["params"] == {
        "nature_juridique": "7361,7367",
        "code_commune": "69381",
        "etat_administratif": "A",
    }


@pytest.mark.parametrize("results", [[], [unite(siret="13000548100028")]])
def test_facts_says_when_the_siret_is_not_found(mocker, results):
    answer(mocker, response(*results))
    assert establishment.facts("13000548100010") == "SIRET 13000548100010 introuvable dans Recherche d'entreprises."


@pytest.mark.parametrize("siret", ["123", "1300054810001A", "13000548100010; DROP"])
def test_facts_refuses_anything_but_fourteen_digits_without_calling(mocker, siret):
    get = answer(mocker)
    assert establishment.facts(siret) == "SIRET refusé : 14 chiffres attendus."
    get.assert_not_called()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (httpx.HTTPStatusError("", request=None, response=httpx.Response(429)), "répond 429"),
        (httpx.ConnectError(""), "ne répond pas"),
    ],
)
def test_main_exits_in_one_line_when_the_api_fails(mocker, error, message):
    mocker.patch.object(establishment.httpx, "get", side_effect=error)
    mocker.patch.object(sys, "argv", ["establishment", "13000548100010"])
    with pytest.raises(SystemExit, match=message):
        establishment.main()


def test_script_runs_as_a_module_from_the_repository_root():
    result = subprocess.run(
        [sys.executable, "-m", "skills.verify_prescriber_authorization.scripts.establishment", "--help"],
        cwd=Path(__file__).parent.parent,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def rows(*values):
    return QueryResult(success=True, data={"columns": [], "rows": list(values), "row_count": len(values)})


FAILED = QueryResult(success=False, data=None, error="timeout")


def answer_sql(mocker, *results):
    return mocker.patch.object(establishment, "execute_autometa_tables_query", side_effect=list(results))


@pytest.mark.parametrize(
    ("results", "lines"),
    [
        (
            [rows([12, "CADA EXEMPLE", "CADA", 1, "2024-01-02"]), rows(["CADA", 1, 3], ["Autre", 0, 1])],
            [
                "Même SIRET sur La plateforme : 12 CADA EXEMPLE — CADA, habilitée, inscrite le 2024-01-02",
                "Même SIREN sur La plateforme : CADA habilitée ×3; Autre non habilitée ×1",
            ],
        ),
        (
            [rows(), FAILED],
            [
                "Même SIRET sur La plateforme : aucune autre organisation",
                "Même SIREN sur La plateforme : requête en échec, à relancer à la main (skill autometa_tables_db)",
            ],
        ),
    ],
)
def test_platform_lists_the_same_siret_and_counts_the_same_siren(mocker, results, lines):
    sql = answer_sql(mocker, *results)
    assert establishment.platform("13000548100010", 77) == lines
    assert [call.kwargs["params"] for call in sql.call_args_list] == [
        {"siret": "13000548100010", "org": 77},
        {"siren": "130005481", "org": 77},
    ]


def test_platform_without_an_organisation_excludes_none(mocker):
    sql = answer_sql(mocker, rows(), rows())
    establishment.platform("13000548100010", None)
    assert {call.kwargs["params"]["org"] for call in sql.call_args_list} == {0}


def test_data_inclusion_names_each_structure_with_its_networks_and_site(mocker):
    answer_sql(
        mocker,
        rows(
            ["dora", "CHRS EXEMPLE", "13000548100010", "Lyon", "https://exemple.fr", ["chrs"]],
            ["soliguide", "ACCUEIL", "13000548100028", "Lyon", None, None],
        ),
    )
    assert establishment.data_inclusion("13000548100010") == (
        "data·inclusion, même SIREN : dora — CHRS EXEMPLE (Lyon, SIRET 13000548100010, réseaux chrs, "
        "https://exemple.fr); soliguide — ACCUEIL (Lyon, SIRET 13000548100028)"
    )


def test_domains_counts_the_members_by_domain(mocker):
    sql = answer_sql(mocker, rows(["exemple.fr", 3], ["gmail.com", 1]))
    assert establishment.domains(77) == "Domaines des membres : exemple.fr ×3; gmail.com ×1"
    assert sql.call_args.kwargs["params"] == {"org": 77}


def test_national_list_reads_the_article_as_lines(mocker):
    article = mocker.MagicMock(
        body="<p>Liste :</p><ul><li>Centres d&rsquo;accueil (CADA)</li><li><b>CHRS</b></li></ul>",
        html_url="https://aide.exemple/articles/1",
    )
    mocker.patch.object(establishment, "get_zendesk").return_value.get_article.return_value = article
    assert establishment.national_list() == (
        "Liste nationale (https://aide.exemple/articles/1) :\nListe :\nCentres d’accueil (CADA)\nCHRS"
    )


def test_national_list_says_when_zendesk_fails(mocker):
    mocker.patch.object(establishment, "get_zendesk").return_value.get_article.side_effect = ZendeskError(503, "down")
    assert establishment.national_list().startswith("Liste nationale indisponible (Zendesk 503: down)")


@pytest.mark.parametrize(("argv", "with_domains"), [(["--org", "77"], True), ([], False)])
def test_main_prints_every_section_and_the_domains_only_for_a_known_organisation(mocker, capsys, argv, with_domains):
    mocker.patch.object(sys, "argv", ["establishment", "13000548100010", *argv])
    mocker.patch.object(establishment, "facts", return_value="faits")
    mocker.patch.object(establishment, "platform", return_value=["siret", "siren"])
    mocker.patch.object(establishment, "domains", return_value="domaines")
    mocker.patch.object(establishment, "data_inclusion", return_value="di")
    mocker.patch.object(establishment, "national_list", return_value="liste")
    establishment.main()
    expected = ["faits", "siret", "siren", *(["domaines"] if with_domains else []), "di", "liste"]
    assert capsys.readouterr().out.splitlines() == expected


def test_main_stops_after_refusing_the_siret(mocker, capsys):
    mocker.patch.object(sys, "argv", ["establishment", "123"])
    platform = mocker.patch.object(establishment, "platform")
    establishment.main()
    assert capsys.readouterr().out == "SIRET refusé : 14 chiffres attendus.\n"
    platform.assert_not_called()
