"""Décrit une table d'autometa_tables_db sans montrer aucune valeur : schémas, colonnes, volumes, unicité, catalogue."""

import argparse
import re
import sys

from sqlalchemy import column, distinct, func, select, table
from sqlalchemy.dialects import postgresql

from lib.query import CallerType, QueryResult, execute_autometa_tables_query

# Why: n_distinct vaut -(1 - null_frac) quand le planificateur n'a vu aucun doublon.
COLUMNS_SQL = """
SELECT n.nspname AS schema, c.relkind IN ('v', 'm') AS is_view, c.reltuples AS row_count,
       a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type, s.null_frac,
       CASE WHEN s.n_distinct < 0 THEN -s.n_distinct * c.reltuples ELSE s.n_distinct END AS distinct_count,
       s.n_distinct < 0 AND abs(1 - s.null_frac + s.n_distinct) < 1e-6 AS is_unique,
       EXISTS (
           SELECT 1 FROM pg_index i
           WHERE i.indrelid = c.oid AND i.indisunique AND i.indisvalid AND i.indpred IS NULL
             AND i.indnkeyatts = 1 AND i.indkey[0] = a.attnum
       ) AS has_unique_index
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
"""
IDENTIFIER = re.compile(r"(^|[\W_])(id|recordid|uuid|siret|siren|nir)([\W_]|$)", re.IGNORECASE)


def run_query(sql: str, params: dict | None = None) -> QueryResult:
    return execute_autometa_tables_query(sql, caller=CallerType.AGENT, params=params, timeout=10)


def read(sql: str, name: str) -> list[dict]:
    result = run_query(sql, {"table": name})
    if not result.success:
        sys.exit(f"autometa_tables_db ne répond pas : {result.error}")
    return [dict(zip(result.data["columns"], row, strict=True)) for row in result.data["rows"]]


def count_exactly(schema: str, name: str, columns: list[dict]) -> bool:
    """Complète les colonnes d'une table sans statistiques par un comptage, abandonné après le délai."""
    identifiers = [c for c in columns if IDENTIFIER.search(c["name"])]
    query = select(
        func.count(),
        *(func.count(column(c["name"])) for c in columns),
        *(func.count(distinct(column(c["name"]))) for c in identifiers),
    ).select_from(table(name, schema=schema))
    result = run_query(str(query.compile(dialect=postgresql.dialect(paramstyle="named"))).replace(":", r"\:"))
    if not result.success:
        return False
    rows, *counts = result.data["rows"][0]
    for c, filled in zip(columns, counts, strict=False):
        c.update(row_count=rows, null_frac=1 - filled / rows if rows else None)
    for c, found in zip(identifiers, counts[len(columns) :], strict=True):
        c.update(distinct_count=found, is_unique=0 < found == counts[columns.index(c)])
    return True


def number(value: float | None) -> str:
    return "?" if value is None or value < 0 else f"{round(value):,}".replace(",", " ")


def one_line(text: str | None) -> str:
    return " ".join((text or "").split()).replace("|", "\\|")


def grain(columns: list[dict], proof: str | None) -> str:
    identifiers = [c for c in columns if IDENTIFIER.search(c["name"])]
    unique = [
        f"`{c['name']}` ({'index unique' if c['has_unique_index'] else proof})"
        for c in identifiers
        if (c["has_unique_index"] or (proof and c["is_unique"])) and not c["null_frac"]
    ]
    if unique:
        return f"Une valeur par ligne : {', '.join(unique)}."
    if not identifiers:
        return "Aucune colonne d'identifiant : chercher ce qui distingue deux lignes avant de les compter."
    if not proof:
        return "Unicité des identifiants inconnue : comparer COUNT(*) et COUNT(DISTINCT …)."
    return "Aucun identifiant unique : ne pas compter les lignes comme des entités, utiliser COUNT(DISTINCT …)."


def describe(schema: str, name: str, columns: list[dict], catalog: dict[int, dict]) -> str:
    # Why: une vue ou une table jamais analysée n'a ni volume ni statistiques.
    estimated = columns[0]["row_count"] >= 0 and any(c["null_frac"] is not None for c in columns)
    proof = "estimé" if estimated else "compté" if count_exactly(schema, name, columns) else None
    names = {c["name"] for c in columns}
    entry = max(catalog.values(), key=lambda e: len(names & e["columns"].keys()), default=None)
    documented = entry["columns"] if entry else {}
    kind = "vue" if columns[0]["is_view"] else "table"
    lines = [
        f"## {schema}.{name} ({kind}, {'≈ ' if estimated else ''}{number(columns[0]['row_count'])} lignes)",
        f"Catalogue : {(entry and one_line(entry['description'])) or 'table non décrite'}",
        grain(columns, proof),
    ]
    if gone := sorted(documented.keys() - names):
        lines.append(f"Au catalogue mais absentes de cette table, ne pas les utiliser : {', '.join(gone)}.")
    lines += ["", "| colonne | type | % NULL | valeurs distinctes | sens |", "|---|---|---|---|---|"]
    for c in columns:
        nulls = "?" if c["null_frac"] is None else f"{c['null_frac']:.1%}"
        lines.append(
            f"| {one_line(c['name'])} | {c['type']} | {nulls} | {number(c['distinct_count'])} "
            f"| {one_line(documented.get(c['name']))} |"
        )
    return "\n".join(lines)


def report(target: str) -> str:
    """Description de chaque table du nom demandé, `nom` ou `schéma.nom`."""
    wanted, _, name = target.replace('"', "").rpartition(".")
    relations: dict[str, list[dict]] = {}
    for row in read(COLUMNS_SQL, name):
        relations.setdefault(row["schema"], []).append(row)
    catalog: dict[int, dict] = {}
    for row in read(CATALOG_SQL, name):
        entry = catalog.setdefault(row["table_id"], {"description": row["table_description"], "columns": {}})
        entry["columns"][row["column_name"]] = row["column_description"]
    if not relations:
        documented = " Le catalogue la décrit encore, mais elle n'existe plus." if catalog else ""
        sys.exit(f"Aucune table {name} dans la base, majuscules et accents compris.{documented}")
    if wanted and wanted not in relations:
        sys.exit(f"Aucune table {name} dans {wanted} ; elle existe dans : {', '.join(relations)}.")
    parts = [
        describe(schema, name, columns, catalog) for schema, columns in relations.items() if wanted in ("", schema)
    ]
    if len(relations) > 1:
        note = f"{name} existe dans plusieurs schémas : {', '.join(relations)}."
        parts.insert(0, f"{note} Le catalogue ne dit pas lequel il décrit : vérifier que le sens convient.")
    return "\n\n".join(parts)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tables", nargs="+", metavar="TABLE", help="nom de table, ou schéma.table")
    for target in parser.parse_args(argv).tables:
        print(report(target), end="\n\n")


if __name__ == "__main__":
    main()
