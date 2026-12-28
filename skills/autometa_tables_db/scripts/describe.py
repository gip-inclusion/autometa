"""Décrit une table d'autometa_tables_db sans montrer aucune valeur : schémas, colonnes, volumes, unicité des identifiants, catalogue."""

import argparse
import re
import sys

from sqlalchemy import column, distinct, func, select, table
from sqlalchemy.dialects import postgresql

from lib.query import CallerType, QueryResult, execute_autometa_tables_query

# Why: l'ordre et la liste sont ceux de SKILL.md, « Règles de sélection des tables ».
READABLE_SCHEMAS = (
    "reporting",
    "public",
    "monrecap",
    "data_inclusion",
    "esat",
    "raw_dora",
    "raw_rdvi",
    "documentation",
)
# Why: n_distinct vaut 0 quand il est inconnu, -(1 - null_frac) quand l'échantillon n'a aucun doublon.
COLUMNS_SQL = """
SELECT n.nspname AS schema, c.relkind IN ('v', 'm') AS is_view, nullif(greatest(c.reltuples, 0), 0) AS row_count,
       cast(greatest(pg_stat_get_last_analyze_time(c.oid), pg_stat_get_last_autoanalyze_time(c.oid)) AS date)
           AS analyzed_on,
       a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type, a.attnotnull AS not_null, s.null_frac,
       CASE WHEN s.null_frac = 1 THEN 0
            WHEN s.n_distinct < 0 THEN -s.n_distinct * nullif(greatest(c.reltuples, 0), 0)
            ELSE nullif(s.n_distinct, 0) END AS distinct_count,
       s.n_distinct < 0 AND abs(1 - s.null_frac + s.n_distinct) < 1e-6 AS is_unique,
       EXISTS (
           SELECT 1 FROM pg_index i
           WHERE i.indrelid = c.oid AND i.indisunique AND i.indisvalid AND i.indpred IS NULL
             AND i.indnkeyatts = 1 AND i.indkey[0] = a.attnum
       ) AS has_unique_index,
       (
           SELECT json_agg(ka.attname ORDER BY k.rank)
           FROM (
               SELECT indrelid, indnkeyatts, cast(indkey AS int2[]) AS attnums FROM pg_index
               WHERE indrelid = c.oid AND indisunique AND indisvalid AND indpred IS NULL AND indexprs IS NULL
                 AND indnkeyatts > 1
               ORDER BY indisprimary DESC, indexrelid LIMIT 1
           ) i
           CROSS JOIN unnest(i.attnums) WITH ORDINALITY k (attnum, rank)
           JOIN pg_attribute ka ON ka.attrelid = i.indrelid AND ka.attnum = k.attnum
           WHERE k.rank <= i.indnkeyatts
       ) AS composite_key
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_stats s ON s.schemaname = n.nspname AND s.tablename = c.relname AND s.attname = a.attname
    AND s.inherited = (c.relkind = 'p')
WHERE c.relkind IN ('r', 'p', 'f', 'v', 'm') AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND c.relname = :table
ORDER BY n.nspname, a.attnum
"""
CATALOG_SQL = """
SELECT table_id, table_description, column_name, column_description
FROM documentation.doc_autometa_tables
WHERE table_name = :table
ORDER BY table_id
"""
IDENTIFIER = re.compile(
    r"(^|[\W_])(id|uid|uuid|recordid|identifiant|n_individu|index_individu|hash|siret|siren|nir)([\W_]|$)",
    re.IGNORECASE,
)
INVISIBLE = str.maketrans({"\n": r"\n", "\r": r"\r", "\t": r"\t", "\u00a0": r"\xa0"})


def run_query(sql: str, params: dict | None = None) -> QueryResult:
    return execute_autometa_tables_query(sql, caller=CallerType.AGENT, params=params, timeout=10)


def read(sql: str, name: str) -> list[dict]:
    result = run_query(sql, {"table": name})
    if not result.success:
        sys.exit(f"autometa_tables_db ne répond pas : {result.error}")
    return [dict(zip(result.data["columns"], row, strict=True)) for row in result.data["rows"]]


def count_exactly(schema: str, name: str, columns: list[dict]) -> str | None:
    """Complète les colonnes d'une table sans statistiques par un comptage ; rend la raison d'un échec."""
    identifiers = [c for c in columns if IDENTIFIER.search(c["name"])]
    query = select(
        func.count(),
        *(func.count(column(c["name"])) for c in columns),
        *(func.count(distinct(column(c["name"]))) for c in identifiers),
    ).select_from(table(name, schema=schema))
    result = run_query(str(query.compile(dialect=postgresql.dialect(paramstyle="named"))).replace(":", r"\:"))
    if not result.success:
        for c in columns:
            c.update(null_frac=None, distinct_count=None, is_unique=False)
        return (result.error or "raison inconnue").splitlines()[0]
    rows, *counts = result.data["rows"][0]
    for c, filled in zip(columns, counts, strict=False):
        c.update(row_count=rows, null_frac=1 - filled / rows if rows else None, distinct_count=None, is_unique=False)
    for c, found in zip(identifiers, counts[len(columns) :], strict=True):
        c.update(distinct_count=found, is_unique=found == counts[columns.index(c)], counted=True)
    return None


def number(value: float | None, exact: bool) -> str:
    return "?" if value is None else f"{'' if exact else '≈ '}{round(value):,}".replace(",", " ")


def share(value: float | None, exact: bool) -> str:
    if value is None:
        return "?"
    if 0 < value < 0.001:
        shown = "<0,1 %"
    elif 0.999 < value < 1:
        shown = ">99,9 %"
    else:
        shown = f"{value * 100:.1f} %".replace(".", ",")
    return shown if exact else f"≈ {shown}"


def quoted(name: str) -> str:
    """Nom exact d'une colonne, ses blancs invisibles rendus lisibles."""
    return f"`{name.translate(INVISIBLE)}`"


def one_line(text: str | None) -> str:
    return " ".join((text or "").split()).replace("|", "\\|")


def uniqueness(c: dict) -> str:
    counted = c.get("counted", False)
    if c["has_unique_index"] or (counted and c["is_unique"] and c["null_frac"] != 1):
        without_null = c["not_null"] or (counted and c["null_frac"] == 0)
        proof = "index unique" if c["has_unique_index"] else "compté"
        return f"unique{'' if without_null else ' hors NULL'} ({proof})"
    if c["null_frac"] == 1:
        return "vide ou presque"
    if c["is_unique"]:
        return f"probablement unique{' hors NULL' if c['null_frac'] else ''}, à vérifier par COUNT(DISTINCT …)"
    if c["distinct_count"] is None:
        return "unicité inconnue, à vérifier par COUNT(DISTINCT …)"
    return "répété"


def grain(columns: list[dict]) -> str:
    if columns[0]["row_count"] == 0:
        return "Table vide : rien à compter."
    verdicts = {
        quoted(c["name"]): uniqueness(c) for c in columns if c["has_unique_index"] or IDENTIFIER.search(c["name"])
    }
    identifiers = f"Identifiants : {' ; '.join(f'{name} {verdict}' for name, verdict in verdicts.items())}."
    key = columns[0]["composite_key"]
    if key and not any(c["has_unique_index"] and c["not_null"] for c in columns):
        without_null = all(c["not_null"] for c in columns if c["name"] in key)
        sentence = (
            f"Une ligne par ({', '.join(map(quoted, key))}){'' if without_null else ' hors NULL'} (index unique)."
        )
        return f"{sentence} {identifiers}" if verdicts else sentence
    if not verdicts:
        return "Aucun identifiant reconnu à son nom : chercher ce qui distingue deux lignes avant de les compter."
    if set(verdicts.values()) == {"répété"}:
        return (
            f"Aucun identifiant unique parmi les colonnes reconnues ({', '.join(verdicts)}) :"
            " ne pas compter les lignes comme des entités, utiliser COUNT(DISTINCT …)."
        )
    return identifiers


def documentation(names: set[str], catalog: dict[int, dict]) -> tuple[str, dict[str, str], list[str]]:
    """Description au catalogue, sens de chaque colonne, colonnes décrites mais absentes de `names`."""
    if not catalog:
        return "table non décrite", {}, []
    best = max(len(names & entry["columns"].keys()) for entry in catalog.values())
    closest = [entry for entry in catalog.values() if len(names & entry["columns"].keys()) == best]
    senses: dict[str, list[str]] = {}
    for entry in closest:
        for name, sense in entry["columns"].items():
            senses.setdefault(name, []).append(one_line(sense))
    gone = sorted(senses.keys() - names)
    description = one_line(closest[0]["description"]) or "table non décrite"
    if len(closest) > 1 or (len(catalog) > 1 and names != senses.keys()):
        cited = [f"« {one_line(e['description']) or 'sans description'} »" for e in catalog.values()]
        description = (
            f"sens incertain, plusieurs tables portent ce nom : {' ; '.join(cited)}."
            " Vérifier que le sens des colonnes convient avant de s'y fier."
        )
    return description, {name: " / ".join(dict.fromkeys(filter(None, found))) for name, found in senses.items()}, gone


def describe(schema: str, name: str, columns: list[dict], catalog: dict[int, dict]) -> str:
    # Why: une vue ou une table jamais analysée n'a ni volume ni statistiques.
    estimated = columns[0]["row_count"] and any(c["null_frac"] is not None for c in columns)
    failure = None if estimated else count_exactly(schema, name, columns)
    rows, analyzed_on = columns[0]["row_count"], columns[0]["analyzed_on"]
    exact = not estimated and failure is None
    analysis = "" if exact or rows is None else f", dernière analyse : {analyzed_on or 'date inconnue'}"
    description, senses, gone = documentation({c["name"] for c in columns}, catalog)
    kind = "vue" if columns[0]["is_view"] else "table"
    lines = [
        f"## {schema}.{name} ({kind}, {number(rows, exact)} lignes{analysis})",
        f"Catalogue : {description}",
        grain(columns),
    ]
    if failure:
        lines.append(f"Comptage impossible : {failure}")
    if gone:
        lines.append(
            f"Au catalogue mais absentes de cette table, ne pas les utiliser : {', '.join(map(quoted, gone))}."
        )
    lines += ["", "| colonne | type | % NULL | valeurs distinctes | sens |", "|---|---|---|---|---|"]
    for c in columns:
        lines.append(
            f"| {quoted(c['name'])} | {c['type']} | {share(c['null_frac'], exact)} "
            f"| {number(c['distinct_count'], c.get('counted', False))} | {senses.get(c['name'], '')} |"
        )
    return "\n".join(lines)


def report(target: str) -> str:
    """Description de `schéma.nom`, ou de chaque table `nom` des schémas lisibles sans accord."""
    wanted, _, name = target.replace('"', "").rpartition(".")
    if wanted == "seeds":
        raise LookupError(f"{target} : le schéma seeds ne se lit jamais, même avec accord.")
    if wanted and wanted not in READABLE_SCHEMAS and not wanted.startswith("raw"):
        raise LookupError(f"{target} : le schéma {wanted} est hors périmètre.")
    relations: dict[str, list[dict]] = {}
    for row in read(COLUMNS_SQL, name):
        relations.setdefault(row["schema"], []).append(row)
    catalog: dict[int, dict] = {}
    for row in read(CATALOG_SQL, name):
        entry = catalog.setdefault(row["table_id"], {"description": row["table_description"], "columns": {}})
        if row["column_name"]:
            entry["columns"][row["column_name"]] = row["column_description"]
    if not relations:
        documented = " Le catalogue la décrit encore, mais elle n'existe plus." if catalog else ""
        raise LookupError(f"Aucune table {name} dans la base, majuscules et accents compris.{documented}")
    if wanted and wanted not in relations:
        raise LookupError(f"Aucune table {name} dans {wanted} ; elle existe dans : {', '.join(relations)}.")
    shown = [wanted] if wanted else [schema for schema in READABLE_SCHEMAS if schema in relations]
    others = ", ".join(schema for schema in relations if schema not in shown)
    rule = "raw* : demander l'accord, puis relancer avec schéma.table ; autres schémas : hors périmètre"
    if not shown:
        raise LookupError(f"{name} existe seulement dans : {others} ({rule}).")
    parts = [describe(schema, name, relations[schema], catalog) for schema in shown]
    if others and not wanted:
        parts.append(f"Non décrite dans : {others} ({rule}).")
    if len(relations) > 1:
        note = f"{name} existe dans plusieurs schémas : {', '.join(relations)}."
        parts.insert(0, f"{note} Le catalogue ne dit pas lequel il décrit : vérifier que le sens convient.")
    return "\n\n".join(parts)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tables", nargs="+", metavar="TABLE", help="nom de table, ou schéma.table")
    missing = False
    for target in parser.parse_args(argv).tables:
        try:
            print(report(target), end="\n\n")
        except LookupError as error:
            missing = True
            print(error, end="\n\n")
    if missing:
        sys.exit(1)


if __name__ == "__main__":
    main()
