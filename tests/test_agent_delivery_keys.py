import logging

import pytest

from lib import agent_delivery

RUN_ID = "29d023bd-a3b1-49e7-8d7f-e6d61ffa3475"
LONG = "mise-a-jour-de-la-fiche-structure-et-des-services-associes-pour-le-departement-du-nord"


@pytest.mark.parametrize(
    ("raw", "key"),
    [
        ("Critique-Export-PDF", "critique-export-pdf"),
        ("évaluation-été-2026", "evaluation-ete-2026"),
        ("avis BOAMP 25_118234", "avis-boamp-25-118234"),
        ("--a//b..c--", "a-b-c"),
        ("🌟 —", ""),
    ],
)
def test_slug_key_keeps_letters_digits_and_single_dashes(raw, key):
    assert agent_delivery.slug_key(raw) == key


def test_slug_key_cuts_a_long_key_to_80_and_keeps_two_long_keys_apart():
    first, second = agent_delivery.slug_key(LONG + "-a"), agent_delivery.slug_key(LONG + "-b")
    assert len(first) == len(second) == 80
    assert first[:71] == LONG[:71]
    assert first != second
    assert agent_delivery.slug_key(LONG + "-a") == first


@pytest.mark.parametrize("variant", [LONG.upper(), LONG.replace("a-jour", "à jour"), LONG.replace("-", " ")])
def test_slug_key_gives_a_long_key_written_another_way_the_same_slug(variant):
    assert agent_delivery.slug_key(variant) == agent_delivery.slug_key(LONG)


def make_output(*keys):
    return {"deliveries": [{"destination": "d", "title": "t", "text": "x", **({"key": k} if k else {})} for k in keys]}


def test_normalize_keys_rewrites_only_the_faulty_key_and_validation_then_passes():
    output = make_output(None, "mep-2026-11", "Évaluation Été", "🌟")
    agent_delivery.normalize_keys(RUN_ID, output)
    assert [d.get("key") for d in output["deliveries"]] == [None, "mep-2026-11", "evaluation-ete", None]
    modes = {"d": "background"}
    assert [e for i, d in enumerate(output["deliveries"]) for e in agent_delivery.delivery_errors(i, d, modes)] == []


@pytest.mark.parametrize(
    "output", [None, "texte", {"deliveries": "pas une liste"}, {"deliveries": ["x", {"key": [42]}, {"key": 4.2}]}]
)
def test_normalize_keys_leaves_what_validation_must_refuse(output):
    before = repr(output)
    agent_delivery.normalize_keys(RUN_ID, output)
    assert repr(output) == before


def test_normalize_keys_logs_neither_the_raw_key_nor_its_slug(caplog):
    caplog.set_level(logging.WARNING, logger="lib.agent_delivery")
    agent_delivery.normalize_keys(RUN_ID, make_output("Relance Mme Dupont candidature 2026"))
    assert caplog.messages == [f"run {RUN_ID} : deliveries[0].key normalisée"]


@pytest.mark.parametrize(
    ("raw", "key"), [("veille--dora", "veille-dora"), ("-a-", "a"), ("Veille--Dora", "veille-dora")]
)
def test_normalize_keys_gives_a_key_the_format_accepts_the_slug_of_its_other_spellings(raw, key):
    output = make_output(raw)
    agent_delivery.normalize_keys(RUN_ID, output)
    assert output["deliveries"][0]["key"] == key


def test_normalize_keys_drops_a_null_key_and_writes_a_number_as_text():
    output = make_output("x", "y")
    output["deliveries"][0]["key"], output["deliveries"][1]["key"] = None, 2026
    agent_delivery.normalize_keys(RUN_ID, output)
    assert [d.get("key", "absente") for d in output["deliveries"]] == ["absente", "2026"]


def keys_after(*deliveries):
    output = {"deliveries": [{"destination": d, "title": "t", "text": "x", "key": k} for d, k in deliveries]}
    agent_delivery.normalize_keys(RUN_ID, output)
    return [d.get("key") for d in output["deliveries"]]


def test_normalize_keys_keeps_two_spellings_of_one_slug_in_a_run_apart():
    keys = keys_after(("d", "Avis BOAMP 25"), ("d", "avis-boamp-25"), ("d", "AVIS boamp 25"))
    assert keys[1] == "avis-boamp-25"
    assert keys[0].startswith("avis-boamp-25-") and keys[2].startswith("avis-boamp-25-")
    assert len(set(keys)) == 3
    assert keys_after(("d", "Avis BOAMP 25"), ("d", "avis-boamp-25"), ("d", "AVIS boamp 25")) == keys


@pytest.mark.parametrize(
    ("deliveries", "keys"),
    [
        ((("d", "Avis BOAMP 25"), ("e", "avis-boamp-25")), ["avis-boamp-25", "avis-boamp-25"]),
        ((("d", "Avis BOAMP 25"), ("d", "Avis BOAMP 25")), ["avis-boamp-25", "avis-boamp-25"]),
        ((("d", 2026), ("d", "2026")), ["2026", "2026"]),
    ],
)
def test_normalize_keys_leaves_one_slug_shared_across_destinations_or_by_one_spelling(deliveries, keys):
    assert keys_after(*deliveries) == keys


def test_normalize_keys_logs_a_collision_without_the_key(caplog):
    caplog.set_level(logging.WARNING, logger="lib.agent_delivery")
    keys_after(("d", "avis-boamp-25"), ("d", "Avis BOAMP 25"))
    assert caplog.messages == [f"run {RUN_ID} : deliveries[1].key a le slug d'une autre clé du run, suffixée"]
