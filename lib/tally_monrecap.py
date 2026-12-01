"""Nouvelles réponses du formulaire de satisfaction Mon Récap, exposées en sortie de cron."""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import Column, DateTime, MetaData, String, Table, Text, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from lib import dashboard_storage
from lib.tally import TallyClient
from web.db import get_engine

logger = logging.getLogger(__name__)

FORM_ID = "3xM8Er"

_metadata = MetaData(schema="dashboard_storage")
_state = Table(
    "tally_monrecap_state",
    _metadata,
    Column("form_id", String, primary_key=True),
    Column("cursor_at", Text, nullable=False),  # ISO 8601 UTC
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

_PII_TYPES = {"INPUT_EMAIL", "INPUT_PHONE"}
_PII_KEYWORDS = {"nom", "prénom", "prenom", "e-mail", "email", "structure", "organisation", "société", "societe"}


def _read_cursor() -> datetime | None:
    dashboard_storage.create_tables(_metadata)
    with get_engine().connect() as conn:
        row = conn.execute(select(_state.c.cursor_at).where(_state.c.form_id == FORM_ID)).first()
    return datetime.fromisoformat(row.cursor_at) if row else None


def _write_cursor(cursor: datetime) -> None:
    stmt = (
        pg_insert(_state)
        .values(
            form_id=FORM_ID,
            cursor_at=cursor.isoformat(),
            updated_at=datetime.now(UTC),
        )
        .on_conflict_do_update(
            index_elements=["form_id"],
            set_={"cursor_at": cursor.isoformat(), "updated_at": datetime.now(UTC)},
        )
    )
    with get_engine().begin() as conn:
        conn.execute(stmt)


def _submission_time(sub: dict) -> datetime | None:
    raw = sub.get("submittedAt") or sub.get("createdAt")
    if not raw:
        return None
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def _is_pii(label: str, q_type: str) -> bool:
    if q_type in _PII_TYPES:
        return True
    return any(kw in label.lower() for kw in _PII_KEYWORDS)


def _format_field(field: dict) -> str | None:
    label = str(field.get("label") or field.get("key") or "")
    q_type = str(field.get("type") or "")
    value = field.get("value")
    if value is None or value == "" or value == []:
        return None
    if _is_pii(label, q_type):
        return None
    if isinstance(value, list):
        text = ", ".join(str(v) for v in value if v is not None)
    else:
        text = str(value)
    return f"**{label}** : {text}" if label else text


def _format_submission(index: int, total: int, sub: dict) -> str:
    t = _submission_time(sub)
    date_str = t.strftime("%Y-%m-%d %H:%M UTC") if t else "date inconnue"
    lines = [f"Réponse {index}/{total} · {date_str}"]
    for field in sub.get("fields", []):
        line = _format_field(field)
        if line:
            lines.append(line)
    return "\n".join(lines)


def _filter_new(subs: list[dict], cursor: datetime | None) -> list[dict]:
    if not cursor:
        return subs
    return [s for s in subs if (t := _submission_time(s)) is not None and t > cursor]


def _start_date(cursor: datetime | None) -> str:
    if cursor:
        return (cursor - timedelta(days=1)).date().isoformat()
    return (datetime.now(UTC) - timedelta(days=30)).date().isoformat()


def main() -> None:
    cursor = _read_cursor()
    start_date = _start_date(cursor)
    since_str = cursor.strftime("%Y-%m-%d") if cursor else start_date

    with TallyClient() as client:
        form = client.get_form(FORM_ID)
        form_name = form.get("name") or form.get("title") or FORM_ID
        all_subs = list(client.iter_submissions(FORM_ID, start_date=start_date, filter="completed"))

    new_subs = _filter_new(all_subs, cursor)

    if not new_subs:
        print(f"Aucune nouvelle réponse complète depuis {since_str}.")
        return

    new_subs.sort(key=lambda s: _submission_time(s) or datetime(2000, 1, 1, tzinfo=UTC))

    latest = max((t for s in new_subs if (t := _submission_time(s))), default=None)

    print(f"Formulaire : {form_name}")
    print(f"Nouvelles réponses complètes depuis {since_str} : {len(new_subs)}")
    print()
    for i, sub in enumerate(new_subs, 1):
        print("---")
        print(_format_submission(i, len(new_subs), sub))
    print("---")

    if latest:
        _write_cursor(latest)
        logger.info("curseur mis à jour : %s, %d nouvelles réponses", latest.isoformat(), len(new_subs))
