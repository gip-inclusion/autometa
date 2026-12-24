"""Description d'une table avant de la requêter — skills/autometa_tables_db/scripts/describe.py."""

import pytest
from sqlalchemy import create_engine, text

from lib.query import QueryResult
from skills.autometa_tables_db.scripts import describe
from web import config

SETUP = """
CREATE SCHEMA documentation;
CREATE SCHEMA desc_a;
CREATE SCHEMA desc_b;
CREATE TABLE documentation.doc_autometa_tables
    (table_id bigint, table_name text, table_description text, column_name text, column_description text);
INSERT INTO documentation.doc_autometa_tables VALUES
    (1, 'desc_visites', 'Une ligne par
visite.', 'id', 'Identifiant | visite'),
    (1, 'desc_visites', 'Une ligne par
visite.', 'ancienne', 'Colonne retirée'),
    (2, 'desc_double', 'Fiche de A', 'propre_a', 'Sens A'),
    (3, 'desc_double', 'Fiche de B', 'propre_b', 'Sens B'),
    (4, 'desc_disparue', 'Partie', 'id', NULL);
CREATE TABLE desc_a.desc_visites AS
    SELECT n AS id, n % 50 AS id_personne, CASE WHEN n % 4 = 0 THEN 'valeur-secrete' END AS note
    FROM generate_series(1, 1000) n;
CREATE TABLE desc_a.desc_participations AS SELECT n % 500 AS id_personne FROM generate_series(1, 1000) n;
CREATE TABLE desc_a.desc_rechargee AS
    SELECT n AS id, nullif(n, 1) AS id_externe FROM generate_series(1, 1000) n;
CREATE TABLE desc_a.desc_double (id int PRIMARY KEY, propre_a int);
CREATE TABLE desc_b.desc_double (propre_b int);
ANALYZE desc_a.desc_visites, desc_a.desc_participations, desc_a.desc_rechargee;
CREATE VIEW desc_a."Desc Vue" AS
    SELECT id AS "Submission ID", id_personne, note AS "Part :note 100%" FROM desc_a.desc_visites;
CREATE VIEW desc_a.desc_lente AS SELECT 1 AS id;
"""
# Why: PostgreSQL n'oublie le volume d'une table vidée que si elle date d'une autre transaction.
RELOAD = """
TRUNCATE desc_a.desc_rechargee;
INSERT INTO desc_a.desc_rechargee VALUES (1, NULL), (2, 2), (3, 3), (4, 4);
"""
TEARDOWN = "DROP SCHEMA IF EXISTS documentation, desc_a, desc_b CASCADE"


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
        "## desc_a.desc_visites (table, ≈ 1 000 lignes)",
        "Catalogue : Une ligne par visite.",
        "Une valeur par ligne : `id` (estimé).",
        "Au catalogue mais absentes de cette table, ne pas les utiliser : ancienne.",
    ]
    assert lines[-3:] == [
        "| id | integer | 0.0% | 1 000 | Identifiant \\| visite |",
        "| id_personne | integer | 0.0% | 50 |  |",
        "| note | text | 75.0% | 1 |  |",
    ]


@pytest.mark.integration
def test_a_table_whose_identifiers_repeat_says_not_to_count_rows(tables_db):
    assert "Aucun identifiant unique" in describe.report("desc_participations")


@pytest.mark.integration
def test_a_view_has_no_statistics_and_is_counted(tables_db):
    lines = describe.report('desc_a."Desc Vue"').splitlines()

    assert lines[0] == "## desc_a.Desc Vue (vue, 1 000 lignes)"
    assert lines[2] == "Une valeur par ligne : `Submission ID` (compté)."
    assert lines[-2:] == [
        "| id_personne | integer | 0.0% | 50 |  |",
        "| Part :note 100% | text | 75.0% | ? |  |",
    ]


@pytest.mark.integration
def test_a_reloaded_table_is_counted_and_an_identifier_with_nulls_is_not_its_key(tables_db):
    lines = describe.report("desc_rechargee").splitlines()

    assert lines[0] == "## desc_a.desc_rechargee (table, 4 lignes)"
    assert lines[2] == "Une valeur par ligne : `id` (compté)."
    assert lines[-1] == "| id_externe | integer | 25.0% | 3 |  |"


@pytest.mark.integration
def test_a_count_that_exceeds_the_delay_leaves_the_volume_unknown(tables_db, mocker):
    execute = describe.execute_autometa_tables_query
    slow = mocker.patch.object(describe, "execute_autometa_tables_query")
    slow.side_effect = lambda sql, **kwargs: (
        execute(sql, **kwargs)
        if kwargs["params"]
        else QueryResult(success=False, data=None, error="canceling statement due to statement timeout")
    )

    lines = describe.report("desc_lente").splitlines()

    assert lines[0] == "## desc_a.desc_lente (vue, ? lignes)"
    assert lines[2].startswith("Unicité des identifiants inconnue")
    assert slow.call_args.kwargs["timeout"] == 10


@pytest.mark.integration
def test_homonyms_each_get_the_catalogue_entry_that_matches_their_columns(tables_db):
    first, a, b = describe.report("desc_double").split("\n\n## ")

    assert first.startswith("desc_double existe dans plusieurs schémas : desc_a, desc_b.")
    assert "Fiche de A" in a and "`id` (index unique)" in a
    assert "Fiche de B" in b and "Aucune colonne d'identifiant" in b


@pytest.mark.integration
@pytest.mark.parametrize(
    "target,message",
    [
        ("desc_b.desc_visites", "Aucune table desc_visites dans desc_b ; elle existe dans : desc_a."),
        ("desc_disparue", "elle n'existe plus"),
        ("desc_inconnue", "Aucune table desc_inconnue dans la base"),
    ],
)
def test_a_table_that_is_not_there_says_where_it_stands(tables_db, target, message):
    with pytest.raises(SystemExit, match=message):
        describe.report(target)


@pytest.mark.integration
def test_a_schema_restricts_the_description_to_its_table(tables_db):
    described = describe.report("desc_b.desc_double")

    assert "## desc_b.desc_double" in described
    assert "## desc_a.desc_double" not in described


def test_an_unreachable_database_stops_with_the_reason(mocker):
    failure = QueryResult(success=False, data=None, error="connexion refusée")
    mocker.patch.object(describe, "execute_autometa_tables_query", return_value=failure)

    with pytest.raises(SystemExit, match="ne répond pas : connexion refusée"):
        describe.main(["candidats"])
