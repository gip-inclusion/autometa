import httpx
import pytest

from lib import finess


def line(kind="structureet", nofinesset="690000001", siret="13000548100010", categorie="CADA"):
    fields = [""] * 32
    fields[0], fields[1], fields[3], fields[15], fields[19], fields[22] = (
        kind,
        nofinesset,
        "CADA EXEMPLE",
        "69001 LYON",
        categorie,
        siret,
    )
    return ";".join(fields)


def establishment(siret="13000548100010", categorie="CADA", nom="CADA EXEMPLE"):
    return {"siret": siret, "categorie": categorie, "raison_sociale": nom, "commune": "69001 LYON"}


def test_parse_keeps_establishments_with_a_siret():
    text = "\n".join([
        "finess;etalab;111;2026-05-12",
        line(),
        line(nofinesset="690000002", siret=""),
        line(kind="geolocalisation", nofinesset="690000003"),
    ])
    assert finess.parse(text) == [
        {
            "nofinesset": "690000001",
            "siret": "13000548100010",
            "siren": "130005481",
            "raison_sociale": "CADA EXEMPLE",
            "categorie": "CADA",
            "commune": "69001 LYON",
        }
    ]


@pytest.mark.parametrize(
    ("rows", "lines"),
    [
        (None, ["FINESS : référentiel pas encore chargé"]),
        (
            [],
            ["FINESS de l'établissement : aucun", "FINESS des autres établissements du SIREN : aucun"],
        ),
        (
            [establishment(), establishment(siret="13000548100028", categorie="CHRS", nom="CHRS EXEMPLE")],
            [
                "FINESS de l'établissement : CADA — CADA EXEMPLE (69001 LYON, SIRET 13000548100010)",
                "FINESS des autres établissements du SIREN : CHRS — CHRS EXEMPLE (69001 LYON, SIRET 13000548100028)",
            ],
        ),
        (
            [establishment(siret="13000548100028", categorie="CHRS")] * 4
            + [establishment(siret="13000548100036", categorie="CADA")] * 2,
            [
                "FINESS de l'établissement : aucun",
                "FINESS des autres établissements du SIREN : CHRS ×4; CADA ×2",
            ],
        ),
    ],
)
def test_describe_names_few_establishments_and_counts_many(rows, lines):
    assert finess.describe("13000548100010", rows) == lines


def resource_response():
    request = httpx.Request("GET", finess.RESOURCE)
    resource = {"checksum": {"value": "abc"}, "last_modified": "2026-05-12", "url": "https://static.example/finess.csv"}
    return httpx.Response(200, json={"resource": resource}, request=request)


def test_main_does_not_download_an_edition_already_loaded(mocker):
    mocker.patch.object(finess, "ensure_schema")
    mocker.patch.object(finess, "loaded", return_value=True)
    get = mocker.patch.object(finess.httpx, "get", return_value=resource_response())
    store = mocker.patch.object(finess, "store")
    finess.main()
    get.assert_called_once()
    store.assert_not_called()


def test_main_loads_a_new_edition(mocker):
    mocker.patch.object(finess, "ensure_schema")
    mocker.patch.object(finess, "loaded", return_value=False)
    csv_response = httpx.Response(200, text=line(), request=httpx.Request("GET", "https://static.example/finess.csv"))
    mocker.patch.object(finess.httpx, "get", side_effect=[resource_response(), csv_response])
    store = mocker.patch.object(finess, "store")
    finess.main()
    store.assert_called_once_with(finess.parse(line()), "abc")


@pytest.mark.integration
def test_store_replaces_the_previous_edition_and_lookup_reads_the_siren():
    finess.ensure_schema()
    finess.store(finess.parse(line(nofinesset="690000009", siret="99999999900017")), "old")
    finess.store(
        finess.parse("\n".join([line(), line(nofinesset="690000002", siret="13000548100028", categorie="CHRS")])),
        "new",
    )
    assert [row["nofinesset"] for row in finess.lookup("13000548100010")] == ["690000001", "690000002"]
    assert finess.lookup("99999999900017") == []
    assert finess.loaded("new")
    assert not finess.loaded("old")
