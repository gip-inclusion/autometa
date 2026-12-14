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

# Questions autorisées à publier — toute question absente (y compris les champs cachés) est ignorée.
_ALLOWED_QUESTION_IDS = {
    "lbVK5o",
    "XxvEad",
    "xX94Bd",
    "VLKbRl",
    "1V2op4",
    "pOPpky",
    "MRdp7E",
    "GxYXye",
    "VLovyj",
    "0BN6Z6",
    "pbR6jZ",
    "RG8vlK",
    "xV0Bgk",
    "erN2gJ",
    "rj2GWo",
    "2EO15e",
}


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


def submission_time(sub: dict) -> datetime | None:
    raw = sub.get("submittedAt") or sub.get("createdAt")
    if not raw:
        return None
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def format_response(response: dict, questions: dict[str, dict]) -> str | None:
    q_id = response.get("questionId", "")
    if q_id not in _ALLOWED_QUESTION_IDS:
        return None
    answer = response.get("answer")
    if answer is None or answer == "" or answer == []:
        return None
    title = (questions.get(q_id) or {}).get("title") or ""
    if isinstance(answer, list):
        text = ", ".join(str(v) for v in answer if v is not None)
    else:
        text = str(answer)
    return f"**{title}** : {text}" if title else text


def format_submission(index: int, total: int, sub: dict, questions: dict[str, dict]) -> str:
    t = submission_time(sub)
    date_str = t.strftime("%Y-%m-%d %H:%M UTC") if t else "date inconnue"
    lines = [f"Réponse {index}/{total} · {date_str}"]
    for response in sub.get("responses", []):
        line = format_response(response, questions)
        if line:
            lines.append(line)
    return "\n".join(lines)


def filter_new(subs: list[dict], cursor: datetime | None) -> list[dict]:
    if not cursor:
        return subs
    return [s for s in subs if (t := submission_time(s)) is not None and t > cursor]


def query_start(cursor: datetime | None) -> str:
    if cursor:
        return (cursor - timedelta(days=1)).date().isoformat()
    return (datetime.now(UTC) - timedelta(days=30)).date().isoformat()


def main() -> None:
    cursor = _read_cursor()
    start = query_start(cursor)
    since_str = cursor.strftime("%Y-%m-%d") if cursor else start

    with TallyClient() as client:
        form = client.get_form(FORM_ID)
        form_name = form.get("name") or form.get("title") or FORM_ID
        # Questions au niveau page (hors soumissions) — même liste sur toutes les pages
        first_page = client.list_submissions(FORM_ID, start_date=start, filter="completed", page=1, limit=1)
        questions = {q["id"]: q for q in first_page.get("questions", [])}
        all_subs = list(client.iter_submissions(FORM_ID, start_date=start, filter="completed"))

    new_subs = filter_new(all_subs, cursor)

    if not new_subs:
        print(f"Aucune nouvelle réponse complète depuis {since_str}.")
        return

    new_subs.sort(key=lambda s: submission_time(s) or datetime(2000, 1, 1, tzinfo=UTC))
    latest = max((t for s in new_subs if (t := submission_time(s))), default=None)

    print(f"Formulaire : {form_name}")
    print(f"Nouvelles réponses complètes depuis {since_str} : {len(new_subs)}")
    print()
    for i, sub in enumerate(new_subs, 1):
        print("---")
        print(format_submission(i, len(new_subs), sub, questions))
    print("---")

    if latest:
        _write_cursor(latest)
        logger.info("curseur mis à jour : %s, %d nouvelles réponses", latest.isoformat(), len(new_subs))
