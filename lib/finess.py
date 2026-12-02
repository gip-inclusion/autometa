"""Établissements FINESS de l'extraction nationale (data.gouv), rangés dans dashboard_storage et lus par SIRET."""

import csv
import io
import logging
from collections import Counter
from datetime import UTC, datetime

import httpx
from sqlalchemy import Column, DateTime, MetaData, String, Table, delete, insert, select
from sqlalchemy.exc import ProgrammingError

from lib import dashboard_storage
from web.db import get_engine

logger = logging.getLogger(__name__)

# Why: identifiant stable de la ressource « Extraction Finess des Etablissements » ; data.gouv la remplace à chaque édition.
RESOURCE = "https://www.data.gouv.fr/api/2/datasets/resources/2ce43ade-8d2c-4d1d-81da-ca06c82abc68/"

_metadata = MetaData(schema="dashboard_storage")
establishments = Table(
    "finess_etablissements",
    _metadata,
    Column("nofinesset", String, primary_key=True),
    Column("siret", String, nullable=False, index=True),
    Column("siren", String, nullable=False, index=True),
    Column("raison_sociale", String, nullable=False),
    Column("categorie", String, nullable=False),
    Column("commune", String, nullable=False),
)
editions = Table(
    "finess_editions",
    _metadata,
    Column("checksum", String, primary_key=True),
    Column("loaded_at", DateTime(timezone=True), nullable=False),
)


def ensure_schema() -> None:
    dashboard_storage.create_tables(_metadata)


def parse(text: str) -> list[dict]:
    """Les établissements de l'extraction qui portent un SIRET."""
    return [
        {
            "nofinesset": row[1],
            "siret": row[22],
            "siren": row[22][:9],
            "raison_sociale": row[3],
            "categorie": row[19],
            "commune": row[15],
        }
        for row in csv.reader(io.StringIO(text), delimiter=";")
        if row[0] == "structureet" and len(row[22]) == 14
    ]


def loaded(checksum: str) -> bool:
    with get_engine().connect() as conn:
        return conn.execute(select(editions).where(editions.c.checksum == checksum)).first() is not None


def store(rows: list[dict], checksum: str) -> None:
    with get_engine().begin() as conn:
        conn.execute(delete(establishments))
        conn.execute(delete(editions))
        for start in range(0, len(rows), 5000):
            conn.execute(insert(establishments), rows[start : start + 5000])
        conn.execute(insert(editions).values(checksum=checksum, loaded_at=datetime.now(UTC)))


def lookup(siret: str) -> list[dict] | None:
    """Les établissements FINESS du même SIREN ; None tant que la table n'a jamais été remplie."""
    try:
        with get_engine().connect() as conn:
            rows = conn.execute(
                select(establishments).where(establishments.c.siren == siret[:9]).order_by(establishments.c.nofinesset)
            )
            return [dict(row._mapping) for row in rows]
    except ProgrammingError as error:
        # Why: seule la table absente (avant le premier passage du cron) est attendue ; le reste remonte.
        if error.orig.pgcode != "42P01":
            raise
        return None


def describe(siret: str, rows: list[dict] | None) -> list[str]:
    """Les lignes FINESS d'une fiche : catégories de l'établissement, puis celles des autres établissements du SIREN."""
    if rows is None:
        return ["FINESS : référentiel pas encore chargé"]
    own = [row for row in rows if row["siret"] == siret]
    others = [row for row in rows if row["siret"] != siret]
    return [
        f"FINESS de l'établissement : {summarize(own)}",
        f"FINESS des autres établissements du SIREN : {summarize(others)}",
    ]


def summarize(rows: list[dict]) -> str:
    """Chaque établissement nommé s'ils sont peu nombreux, sinon le compte par catégorie."""
    if len(rows) <= 5:
        return (
            "; ".join(
                f"{row['categorie']} — {row['raison_sociale']} ({row['commune']}, SIRET {row['siret']})" for row in rows
            )
            or "aucun"
        )
    return "; ".join(
        f"{categorie} ×{count}" for categorie, count in Counter(row["categorie"] for row in rows).most_common()
    )


def main() -> None:
    """Point d'entrée du cron : recharge le référentiel quand data.gouv publie une nouvelle édition."""
    ensure_schema()
    resource = httpx.get(RESOURCE, timeout=10).raise_for_status().json()["resource"]
    checksum = resource["checksum"]["value"]
    if loaded(checksum):
        logger.info("FINESS : édition déjà chargée (%s)", resource["last_modified"])
        return
    # Why: environ 35 Mo, servis par le CDN de data.gouv.
    text = httpx.get(resource["url"], timeout=httpx.Timeout(120, connect=10)).raise_for_status().text
    rows = parse(text)
    store(rows, checksum)
    logger.info("FINESS : %d établissements chargés (%s)", len(rows), resource["last_modified"])
