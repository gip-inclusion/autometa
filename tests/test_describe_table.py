"""Description d'une table avant de la requêter — skills/autometa_tables_db/scripts/describe.py."""

from datetime import date

import pytest
from sqlalchemy import create_engine, text

from lib.query import QueryResult
from skills.autometa_tables_db.scripts import describe
from web import config

SETUP = """
CREATE SCHEMA documentation;
CREATE SCHEMA reporting;
CREATE SCHEMA esat;
CREATE SCHEMA raw_desc;
CREATE SCHEMA seeds;
CREATE SCHEMA staging_desc;
CREATE TABLE documentation.doc_autometa_tables
    (table_id bigint, table_name text, table_description text, column_name text, column_description text);
INSERT INTO documentation.doc_autometa_tables VALUES
    (1, 'desc_visites', 'Une ligne par
visite.', 'id', 'Identifiant | visite'),
    (1, 'desc_visites', 'Une ligne par
visite.', 'ancienne', 'Colonne retirée'),
    (2, 'desc_double', 'Fiche de A', 'propre_a', 'Sens A'),
    (3, 'desc_double', 'Fiche de B', 'propre_b', 'Sens B'),
    (4, 'desc_disparue', 'Partie', 'id', NULL),
    (5, 'desc_participations', 'Une ligne par participation', NULL, NULL),
    (6, 'desc_homonyme', 'Utilisateurs de A', 'kind', 'Type A'),
    (7, 'desc_homonyme', 'Utilisateurs de B', 'kind', 'Type B'),
    (8, 'desc_partielle', 'Fiche proche', 'id', 'Clé proche'),
    (8, 'desc_partielle', 'Fiche proche', 'retiree', NULL),
    (9, 'desc_partielle', 'Fiche lointaine', 'autre', NULL),
    (10, 'desc_lacunaire', 'Utilisateurs du Marché', 'kind', 'Type acheteur'),
    (11, 'desc_lacunaire', 'Utilisateurs de Dora', 'id', NULL);
CREATE TABLE reporting.desc_visites AS
    SELECT n AS id, n % 50 AS id_personne, CASE WHEN n % 4 = 0 THEN 'valeur-secrete' END AS note
    FROM generate_series(1, 1000) n;
CREATE TABLE reporting.desc_participations AS SELECT n % 500 AS id_personne FROM generate_series(1, 1000) n;
CREATE TABLE reporting.desc_rechargee AS
    SELECT n AS id, nullif(n, 1) AS id_externe FROM generate_series(1, 1000) n;
CREATE TABLE reporting.desc_double (id int PRIMARY KEY, propre_a int);
CREATE TABLE esat.desc_double (propre_b int);
ANALYZE reporting.desc_visites, reporting.desc_participations, reporting.desc_rechargee;
CREATE VIEW reporting."Desc Vue" AS
    SELECT id AS "Submission ID", id_personne, note AS "Part :note 100%" FROM reporting.desc_visites;
CREATE VIEW reporting.desc_lente AS SELECT 1 AS id;
CREATE VIEW reporting.desc_cassee AS SELECT 1 / (n - 1) AS id FROM generate_series(1, 2) n;
CREATE TABLE raw_desc.desc_double (id int);
CREATE TABLE staging_desc.desc_double (id int);
CREATE TABLE seeds.desc_double (id int);
CREATE TABLE raw_desc.desc_brute AS SELECT 1 AS id;
CREATE TABLE seeds.desc_referentiel AS SELECT 1 AS id;
CREATE TABLE reporting.desc_vide (id int);
CREATE TABLE reporting.desc_perimee WITH (autovacuum_enabled = false) AS
    SELECT n AS id, nullif(n, 1) AS id_externe, '{}'::json AS contenu, point(n, n) AS position
    FROM generate_series(1, 2000) n;
ANALYZE reporting.desc_vide, reporting.desc_perimee;
INSERT INTO reporting.desc_perimee (id) VALUES (1);
ALTER TABLE reporting.desc_perimee ADD COLUMN id_recent int;
CREATE TABLE reporting.desc_index
    (id_total int, id_partiel int, id_compose int, id_nullable int UNIQUE, id_cle int PRIMARY KEY);
CREATE UNIQUE INDEX ON reporting.desc_index (id_partiel) WHERE id_partiel > 1;
CREATE UNIQUE INDEX ON reporting.desc_index (id_compose, id_cle);
INSERT INTO reporting.desc_index SELECT 1, 1, 1, nullif(n, 1), n FROM generate_series(1, 100) n;
ANALYZE reporting.desc_index;
CREATE TABLE reporting.desc_partitionnee (id int PRIMARY KEY, id_personne int) PARTITION BY RANGE (id);
CREATE TABLE reporting.desc_partition_1 PARTITION OF reporting.desc_partitionnee FOR VALUES FROM (1) TO (501);
CREATE TABLE reporting.desc_partition_2 PARTITION OF reporting.desc_partitionnee FOR VALUES FROM (501) TO (1001);
INSERT INTO reporting.desc_partitionnee SELECT n, n % 50 FROM generate_series(1, 1000) n;
ANALYZE reporting.desc_partitionnee;
CREATE TABLE reporting.desc_homonyme AS SELECT 1 AS id, 'x' AS kind;
CREATE TABLE reporting.desc_partielle AS SELECT 1 AS id;
CREATE TABLE reporting.desc_lacunaire AS SELECT 'x' AS kind, 'y' AS main_activity, 'z' AS email;
CREATE TABLE reporting.desc_cle_multiple (id_rdv int, id_usager int, PRIMARY KEY (id_rdv, id_usager));
INSERT INTO reporting.desc_cle_multiple SELECT r, u FROM generate_series(1, 50) r, generate_series(1, 3) u;
CREATE TABLE reporting.desc_cle_et_externe
    (rang int, lot int, externe int UNIQUE, PRIMARY KEY (lot, rang));
INSERT INTO reporting.desc_cle_et_externe VALUES (1, 1, NULL), (2, 1, NULL);
CREATE TABLE reporting.desc_cle_nullable (rang int, lot int, note int, UNIQUE (lot, rang) INCLUDE (note));
CREATE UNIQUE INDEX ON reporting.desc_cle_nullable (note, (rang + 1));
INSERT INTO reporting.desc_cle_nullable VALUES (1, 1, 1), (2, 1, 1);
CREATE TABLE reporting.desc_cle_nommee (numero_pass text PRIMARY KEY, id_structure int);
INSERT INTO reporting.desc_cle_nommee SELECT 'P' || n, n % 5 FROM generate_series(1, 100) n;
CREATE TABLE reporting.desc_noms AS SELECT 1 AS "D'après vous,  [a|b] ", 2 AS "Deux
lignes", 3 AS "Adresse ";
CREATE TABLE reporting.desc_presque_vide AS
    SELECT CASE WHEN n <= 8 THEN n END AS rare FROM generate_series(1, 20000) n;
CREATE TABLE reporting.desc_perimee_statut AS SELECT n % 50 AS statut FROM generate_series(1, 1000) n;
CREATE TABLE reporting.desc_illisible AS SELECT n % 50 AS statut FROM generate_series(1, 1000) n;
ANALYZE reporting.desc_cle_multiple, reporting.desc_cle_nommee, reporting.desc_perimee_statut, reporting.desc_illisible;
"""
# Why: PostgreSQL n'oublie le volume d'une table vidée que si elle date d'une autre transaction.
RELOAD = """
TRUNCATE reporting.desc_rechargee;
INSERT INTO reporting.desc_rechargee VALUES (1, NULL), (2, 2), (3, 3), (4, 4);
TRUNCATE reporting.desc_perimee_statut, reporting.desc_illisible;
INSERT INTO reporting.desc_perimee_statut VALUES (1), (1), (2), (2);
"""
TEARDOWN = "DROP SCHEMA IF EXISTS documentation, reporting, esat, raw_desc, seeds, staging_desc CASCADE"


@pytest.fixture
def tables_db(_db, mocker):
    engine = create_engine(config.DATABASE_URL)
    with engine.begin() as conn:
        conn.exec_driver_sql(TEARDOWN)
        conn.exec_driver_sql(SETUP.replace("%", "%%"))
    with engine.begin() as conn:
        conn.exec_driver_sql(RELOAD)
    mocker.patch.object(config, "AUTOMETA_TABLES_DATABASE_URL", config.DATABASE_URL)
    yield
    with engine.begin() as conn:
        conn.execute(text(TEARDOWN))
    engine.dispose()


@pytest.mark.integration
def test_a_table_is_described_from_statistics_without_showing_values(tables_db):
    lines = describe.report("desc_visites").splitlines()

    assert lines[:4] == [
        f"## reporting.desc_visites (table, ≈ 1 000 lignes, dernière analyse : {date.today()})",
        "Catalogue : Une ligne par visite.",
        "Identifiants : `id` probablement unique, à vérifier par COUNT(DISTINCT …) ; `id_personne` répété.",
        "Au catalogue mais absentes de cette table, ne pas les utiliser : `ancienne`.",
    ]
    assert lines[-3:] == [
        "| `id` | integer | ≈ 0,0 % | ≈ 1 000 | Identifiant \\| visite |",
        "| `id_personne` | integer | ≈ 0,0 % | ≈ 50 |  |",
        "| `note` | text | ≈ 75,0 % | ≈ 1 |  |",
    ]


@pytest.mark.integration
def test_a_table_whose_identifiers_repeat_says_not_to_count_rows(tables_db):
    lines = describe.report("desc_participations").splitlines()

    assert lines[1] == "Catalogue : Une ligne par participation"
    assert lines[2].startswith("Aucun identifiant unique parmi les colonnes reconnues (`id_personne`)")


@pytest.mark.integration
def test_a_view_has_no_statistics_and_is_counted(tables_db):
    lines = describe.report('reporting."Desc Vue"').splitlines()

    assert lines[0] == "## reporting.Desc Vue (vue, 1 000 lignes)"
    assert lines[2] == "Identifiants : `Submission ID` unique (compté) ; `id_personne` répété."
    assert lines[-2:] == [
        "| `id_personne` | integer | 0,0 % | 50 |  |",
        "| `Part :note 100%` | text | 75,0 % | ? |  |",
    ]


@pytest.mark.integration
def test_a_reloaded_table_is_counted_and_an_identifier_with_nulls_is_not_its_key(tables_db):
    lines = describe.report("desc_rechargee").splitlines()

    assert lines[0] == "## reporting.desc_rechargee (table, 4 lignes)"
    assert lines[2] == "Identifiants : `id` unique (compté) ; `id_externe` unique hors NULL (compté)."
    assert lines[-1] == "| `id_externe` | integer | 25,0 % | 3 |  |"


@pytest.mark.integration
def test_statistics_never_assert_uniqueness_and_unknown_figures_stay_unknown(tables_db):
    lines = describe.report("desc_perimee").splitlines()

    assert lines[2] == (
        "Identifiants : `id` probablement unique, à vérifier par COUNT(DISTINCT …)"
        " ; `id_externe` probablement unique hors NULL, à vérifier par COUNT(DISTINCT …)"
        " ; `id_recent` unicité inconnue, à vérifier par COUNT(DISTINCT …)."
    )
    assert lines[-4:] == [
        "| `id_externe` | integer | ≈ <0,1 % | ≈ 1 999 |  |",
        "| `contenu` | json | ≈ 0,0 % | ? |  |",
        "| `position` | point | ≈ 0,0 % | ? |  |",
        "| `id_recent` | integer | ? | ? |  |",
    ]


@pytest.mark.integration
def test_an_empty_table_says_it_is_empty(tables_db):
    lines = describe.report("desc_vide").splitlines()

    assert lines[0] == "## reporting.desc_vide (table, 0 lignes)"
    assert lines[2] == "Table vide : rien à compter."


@pytest.mark.integration
def test_only_a_whole_single_column_unique_index_proves_uniqueness(tables_db):
    assert describe.report("desc_index").splitlines()[2] == (
        "Identifiants : `id_total` répété ; `id_partiel` répété ; `id_compose` répété"
        " ; `id_nullable` unique hors NULL (index unique) ; `id_cle` unique (index unique)."
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "name,expected",
    [
        (
            "desc_cle_multiple",
            "Une ligne par (`id_rdv`, `id_usager`) (index unique). Identifiants : `id_rdv` répété ; `id_usager` répété.",
        ),
        ("desc_cle_nullable", "Une ligne par (`lot`, `rang`) hors NULL (index unique)."),
        (
            "desc_cle_et_externe",
            "Une ligne par (`lot`, `rang`) (index unique). Identifiants : `externe` unique hors NULL (index unique).",
        ),
        ("desc_cle_nommee", "Identifiants : `numero_pass` unique (index unique) ; `id_structure` répété."),
    ],
)
def test_the_key_given_by_an_index_is_found_whatever_its_names_and_width(tables_db, name, expected):
    assert describe.report(name).splitlines()[2] == expected


@pytest.mark.integration
def test_column_names_are_given_exactly(tables_db):
    names = [line.split(" | integer")[0] for line in describe.report("desc_noms").splitlines()[-3:]]

    assert names == ["| `D'après vous,  [a|b] `", r"| `Deux\nlignes`", r"| `Adresse\xa0`"]


@pytest.mark.integration
def test_an_almost_empty_column_is_not_shown_as_empty(tables_db):
    assert describe.report("desc_presque_vide").splitlines()[-1] == "| `rare` | integer | >99,9 % | ? |  |"


@pytest.mark.integration
def test_statistics_older_than_a_reload_are_dropped(tables_db):
    assert describe.report("desc_perimee_statut").splitlines()[-1] == "| `statut` | integer | 0,0 % | ? |  |"


@pytest.mark.integration
def test_statistics_older_than_a_reload_are_dropped_when_the_count_fails(tables_db, mocker):
    execute = describe.execute_autometa_tables_query
    mocker.patch.object(describe, "execute_autometa_tables_query").side_effect = lambda sql, **kwargs: (
        execute(sql, **kwargs) if kwargs["params"] else QueryResult(success=False, data=None, error="délai dépassé")
    )

    assert describe.report("desc_illisible").splitlines()[-1] == "| `statut` | integer | ? | ? |  |"


@pytest.mark.integration
def test_catalog_entries_that_match_equally_are_all_cited(tables_db):
    lines = describe.report("desc_homonyme").splitlines()

    assert lines[1].startswith("Catalogue : sens incertain, plusieurs tables portent ce nom : ")
    assert "« Utilisateurs de A » ; « Utilisateurs de B »" in lines[1]
    assert lines[-1].endswith("| Type A / Type B |")


@pytest.mark.integration
def test_a_partial_match_among_several_catalog_entries_is_uncertain(tables_db):
    lines = describe.report("desc_partielle").splitlines()

    assert "sens incertain" in lines[1]
    assert "« Fiche proche » ; « Fiche lointaine »" in lines[1]
    assert lines[-1].endswith("| Clé proche |")


@pytest.mark.integration
def test_a_table_with_columns_its_homonym_does_not_describe_is_uncertain(tables_db):
    assert "sens incertain" in describe.report("desc_lacunaire").splitlines()[1]


@pytest.mark.parametrize(
    "name", ["uid", "identifiant_contrat", "N_INDIVIDU", "INDEX_INDIVIDU", "hash_numéro_pass_iae", "Submission ID"]
)
def test_identifier_names_are_recognised(name):
    assert describe.IDENTIFIER.search(name)


@pytest.mark.integration
def test_a_partitioned_table_is_described_as_a_whole(tables_db):
    lines = describe.report("desc_partitionnee").splitlines()

    assert lines[0].startswith("## reporting.desc_partitionnee (table, ≈ 1 000 lignes")
    assert lines[2] == "Identifiants : `id` unique (index unique) ; `id_personne` répété."
    assert lines[-1] == "| `id_personne` | integer | ≈ 0,0 % | ≈ 50 |  |"


@pytest.mark.integration
def test_a_failed_count_gives_the_first_line_of_the_error(tables_db):
    lines = describe.report("desc_cassee").splitlines()

    assert lines[0] == "## reporting.desc_cassee (vue, ? lignes)"
    assert lines[3].startswith("Comptage impossible : ")
    assert lines[3].endswith("division by zero")


@pytest.mark.integration
def test_a_count_that_exceeds_the_delay_leaves_the_volume_unknown(tables_db, mocker):
    execute = describe.execute_autometa_tables_query
    slow = mocker.patch.object(describe, "execute_autometa_tables_query")
    slow.side_effect = lambda sql, **kwargs: (
        execute(sql, **kwargs)
        if kwargs["params"]
        else QueryResult(success=False, data=None, error="canceling statement due to statement timeout\nCONTEXT: suite")
    )

    lines = describe.report("desc_lente").splitlines()

    assert lines[0] == "## reporting.desc_lente (vue, ? lignes)"
    assert lines[2] == "Identifiants : `id` unicité inconnue, à vérifier par COUNT(DISTINCT …)."
    assert lines[3:5] == ["Comptage impossible : canceling statement due to statement timeout", ""]
    assert slow.call_args.kwargs["timeout"] == 10


@pytest.mark.integration
def test_homonyms_readable_without_consent_are_described_and_the_others_named(tables_db):
    first, a, b = describe.report("desc_double").split("\n\n## ")

    assert first.startswith("desc_double existe dans plusieurs schémas : ")
    assert a.startswith("reporting.") and "Fiche de A" in a and "Table vide" in a
    assert b.startswith("esat.") and "Fiche de B" in b
    assert "Non décrite dans : raw_desc, seeds, staging_desc (raw* : demander l'accord" in b


@pytest.mark.integration
def test_a_raw_table_is_described_when_its_schema_is_named(tables_db):
    assert describe.report("raw_desc.desc_brute").startswith("## raw_desc.desc_brute (table, 1 lignes)")


@pytest.mark.integration
def test_a_bad_name_does_not_drop_the_following_ones(tables_db, capsys):
    with pytest.raises(SystemExit) as stop:
        describe.main(["desc_inconnue", "desc_visites"])

    assert stop.value.code == 1
    printed = capsys.readouterr().out
    assert "Aucune table desc_inconnue" in printed
    assert "## reporting.desc_visites" in printed


@pytest.mark.integration
@pytest.mark.parametrize(
    "target,message",
    [
        ("esat.desc_visites", "Aucune table desc_visites dans esat ; elle existe dans : reporting."),
        ("desc_brute", "desc_brute existe seulement dans : raw_desc"),
        ("seeds.desc_referentiel", "ne se lit jamais"),
        ("staging_desc.desc_double", "le schéma staging_desc est hors périmètre"),
        ("desc_disparue", "elle n'existe plus"),
        ("desc_inconnue", "Aucune table desc_inconnue dans la base"),
    ],
)
def test_a_table_that_cannot_be_described_says_why(tables_db, target, message):
    with pytest.raises(LookupError, match=message):
        describe.report(target)


@pytest.mark.integration
def test_a_schema_restricts_the_description_to_its_table(tables_db):
    described = describe.report("esat.desc_double")

    assert "## esat.desc_double" in described
    assert "## reporting.desc_double" not in described


def test_an_unreachable_database_stops_with_the_reason(mocker):
    failure = QueryResult(success=False, data=None, error="connexion refusée")
    mocker.patch.object(describe, "execute_autometa_tables_query", return_value=failure)

    with pytest.raises(SystemExit, match="ne répond pas : connexion refusée"):
        describe.main(["candidats"])
