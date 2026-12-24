"""Cron runner for data refresh scripts."""

import argparse
import collections
import datetime as dt
import hashlib
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from lib import facade_imports, script_hosts, variants
from web.helpers import sanitize_for_log, utcnow
from web.s3 import S3Store

from . import alerts, config, publications, s3
from .database import get_db
from .log import setup_logging
from .models import CronBatchRun, CronRun, CronTaskState, Dashboard, DashboardPublication, FacadeAuditState
from .redaction import redact

logger = logging.getLogger(__name__)

# Defaults
DEFAULT_TIMEOUT = 300  # 5 minutes
# Why: un cron multi-sources qui a produit une partie de ses fichiers sort en 3 — le run est un
# échec (historique, alertes), mais ce qu'il a écrit est conservé, sinon une déclinaison en panne
# priverait toutes les autres de leur rafraîchissement.
PARTIAL_EXIT_CODE = 3
MAX_OUTPUT_SIZE = 50_000
MAX_LOGGED_LINES = 20_000
# Why: sous les 10 connexions que botocore garde par client — au-delà, les appels attendraient une
# connexion libre au lieu de partir en parallèle.
S3_WORKERS = 8

SCHEDULE_PRESETS = {
    "daily": "0 6 * * *",
    "weekly": "0 6 * * 1",
    "monthly": "0 6 1 * *",
}
_CRONTAB_TO_CADENCE = {crontab: token for token, crontab in SCHEDULE_PRESETS.items()}

DASHBOARD_BATCH = "tableaux-internes"
# Why: partagées en externe, les publications ont leur propre lot, sans budget — une publication
# cassée doit se voir chaque jour, pas être sautée parce qu'un TDB interne a mangé le temps.
PUBLICATION_BATCH = "tableaux-publies"
# (heure, minute) UTC auxquelles cron.json démarre chaque lot — recopie de cron.json.
BATCH_START = {
    "synchros": (2, 0),
    "maintenance": (6, 0),
    "tableaux-internes": (6, 0),
    "tableaux-publies": (6, 0),
    "xl": (1, 0),
}
# Taille du conteneur de chaque lot — recopie de cron.json, M quand il n'en dit rien.
BATCH_SIZE = {
    "synchros": "M",
    "maintenance": "M",
    "tableaux-internes": "L",
    "tableaux-publies": "L",
    "xl": "XL",
}


def cadence(schedule: str) -> str:
    """Reduce a stored schedule (crontab or cadence token) to a runner cadence: daily|weekly|monthly."""
    # Why: the 06:00 dispatcher only honors day-level scheduling. is_valid_schedule restricts stored
    # values to the three presets; this daily fallback only guards legacy or backfilled rows.
    if schedule in SCHEDULE_PRESETS:
        return schedule
    return _CRONTAB_TO_CADENCE.get(schedule, "daily")


def is_valid_schedule(schedule: str) -> bool:
    """A storable schedule: a cadence token (daily|weekly|monthly) or its exact preset crontab."""
    # Why: the 06:00 dispatcher only honors these three cadences. Accepting an arbitrary crontab would
    # store a schedule that silently runs daily — reject it until a real scheduler lands.
    return schedule in SCHEDULE_PRESETS or schedule in _CRONTAB_TO_CADENCE


# Cron statuses that count as "broken" for Slack alerts
BROKEN_STATUSES = {"failure", "timeout"}
# Why: une requête en échec ne fait pas planter le script : il peut sortir en 0 avec des fichiers en
# partie périmés. Ni un succès, ni une panne : ses fichiers sont gardés, le récap le dit, et seul
# `success` clôt une panne, sinon Slack annoncerait « rétabli » pendant que la source reste à terre.
DEGRADED_STATUS = "degraded"


def parse_frontmatter_text(content: str) -> dict:
    """Parse YAML front-matter from a string.

    Returns dict of key-value pairs. Returns {} if no front-matter.
    """
    if not content.startswith("---"):
        return {}

    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}

    meta = {}
    for line in parts[1].strip().split("\n"):
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip().lower()] = value.strip()
    return meta


def parse_frontmatter(md_path: Path) -> dict:
    """Parse YAML front-matter from a markdown file.

    Returns dict of key-value pairs. Returns {} if no front-matter.
    """
    try:
        content = md_path.read_text()
    except OSError:
        return {}

    return parse_frontmatter_text(content)


def is_enabled(meta: dict) -> bool:
    return meta.get("cron", "true").lower() not in ("false", "no", "0", "off")


def get_timeout(meta: dict) -> int:
    try:
        return int(meta["timeout"])
    except KeyError, ValueError:
        return DEFAULT_TIMEOUT


def get_schedule(meta: dict) -> str:
    return meta.get("schedule", "daily").lower()


def get_batch(meta: dict) -> str | None:
    """Le lot déclaré par la tâche. Chaque lot est une ligne de cron.json, donc un conteneur."""
    return meta.get("batch", "").strip().lower() or None


def last_batch_start(batch: str, now: dt.datetime) -> dt.datetime:
    """Dernier départ planifié du lot, en UTC comme cron.json."""
    hour, minute = BATCH_START.get(batch, (6, 0))
    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return start if start <= now else start - dt.timedelta(days=1)


def runs_on(schedule: str, day: dt.datetime) -> bool:
    reduced = cadence(schedule)
    if reduced == "weekly":
        return day.weekday() == 0
    if reduced == "monthly":
        return day.day == 1
    return True


def is_due(schedule: str, batch: str) -> bool:
    """Le jour qui compte est celui du départ du lot : un lot qui déborde après minuit reste celui de la veille."""
    return runs_on(schedule, last_batch_start(batch, utcnow()))


def missed_last_due(task: dict, batch: str) -> bool:
    """Échéance hebdo ou mensuelle passée sans que la tâche ait réellement tourné depuis (lot tué, sauté)."""
    due = last_batch_start(batch, utcnow())
    while not runs_on(task["schedule"], due):
        due -= dt.timedelta(days=1)
    try:
        with get_db() as session:
            ran = session.scalar(
                select(CronRun.id)
                .where(
                    CronRun.app_slug == task["slug"],
                    CronRun.started_at >= due,
                    CronRun.status.in_(("success", "degraded", "failure", "timeout")),
                )
                .limit(1)
            )
    except SQLAlchemyError as e:
        logger.warning("cron %s : historique illisible, pas de rattrapage (%s)", sanitize_for_log(task["slug"]), e)
        return False
    return ran is None


def next_cron_run(schedule: str, batch: str, now=None):
    """Prochain départ du lot de la tâche, selon sa cadence."""
    start = last_batch_start(batch, now or utcnow()) + dt.timedelta(days=1)
    while not runs_on(schedule, start):
        start += dt.timedelta(days=1)
    return start


def set_cron_enabled(app_slug: str, enabled: bool) -> bool:
    """Enable/disable a cron task. Dashboards → `dashboards.cron_enabled`; system tasks → `cron_task_states`."""
    with get_db() as session:
        dashboard = session.scalar(select(Dashboard).where(Dashboard.slug == app_slug))
        if dashboard is not None:
            dashboard.cron_enabled = enabled
            return True

        task_dir = config.CRON_DIR / app_slug
        if not (task_dir / "cron.py").exists():
            return False

        # Why: CRON.md est baké dans l'image — l'y écrire ne survivrait pas au déploiement suivant.
        # Revenir au défaut du dépôt efface l'exception, sans quoi le front-matter serait gelé.
        if enabled == is_enabled(parse_frontmatter(task_dir / "CRON.md")):
            session.execute(delete(CronTaskState).where(CronTaskState.slug == app_slug))
        else:
            session.merge(CronTaskState(slug=app_slug, enabled=enabled, updated_at=utcnow()))
        return True


def stored_task_states() -> dict[str, bool]:
    """État d'activation des tâches système enregistré en base, par slug."""
    # Why: une base injoignable ne doit pas empêcher les tâches système de tourner — le
    # front-matter reprend la main, comme avant que l'état ne vive en base.
    try:
        with get_db() as session:
            return dict(session.execute(select(CronTaskState.slug, CronTaskState.enabled)).all())
    except SQLAlchemyError as e:
        logger.warning("cron : état d'activation illisible, front-matter utilisé (%s)", e)
        return {}


def discover_from_dir(base_dir: Path, md_name: str, tier: str) -> list[dict]:
    """Discover cron tasks from a directory."""
    tasks = []
    if not base_dir.exists():
        return tasks

    for folder in sorted(base_dir.iterdir()):
        if not folder.is_dir():
            continue
        cron_script = folder / "cron.py"
        if not cron_script.exists():
            continue

        meta = parse_frontmatter(folder / md_name)
        batch = get_batch(meta)
        if batch is None:
            # Why: un lot fourre-tout absorbait toute tâche muette, tableaux de bord compris, et
            # personne ne voyait la chaîne grandir. Un lot non déclaré est désormais une erreur.
            raise ValueError(f"cron {folder.name}: aucun batch déclaré dans {md_name}")

        tasks.append({
            "slug": folder.name,
            "title": meta.get("title", folder.name),
            "tier": tier,
            "path": str(folder),
            "cron_path": str(cron_script),
            "enabled": is_enabled(meta),
            "timeout": get_timeout(meta),
            "schedule": get_schedule(meta),
            "batch": batch,
        })

    return tasks


def discover_from_s3() -> list[dict]:
    """Cron tasks for apps flagged `has_cron`; cron metadata from the DB row, script presence from S3."""
    if not config.S3_BUCKET:
        return []

    with get_db() as session:
        rows = session.execute(
            select(
                Dashboard.slug,
                Dashboard.title,
                Dashboard.cron_enabled,
                Dashboard.cron_timeout,
                Dashboard.cron_schedule,
            )
            .where(Dashboard.has_cron, ~Dashboard.is_archived)
            .order_by(Dashboard.slug)
        ).all()

    if not rows:
        return []

    # Why: one list_objects_v2 over the bucket beats one HeadObject per dashboard — discovery
    # runs on every cron pass, and a per-slug exists() check floods S3 calls (and DEBUG logs).
    cron_slugs = {
        entry["path"].rsplit("/", 1)[0]
        for entry in s3.interactive.list_files("", raise_errors=True)
        if entry["path"].endswith("/cron.py")
    }

    tasks = []
    for slug, title, enabled, timeout, schedule in rows:
        if slug not in cron_slugs:
            logger.warning("Dashboard %s has has_cron=true but no cron.py on S3", slug)
            continue

        tasks.append({
            "slug": slug,
            "title": title,
            "tier": "app",
            "source": "s3",
            "path": slug,
            "cron_path": f"{slug}/cron.py",
            "enabled": enabled,
            "timeout": timeout,
            "schedule": schedule,
            "batch": DASHBOARD_BATCH,
        })

    return tasks


def discover_publications() -> list[dict]:
    """Tasks for active, non-paused publications; schedule/timeout from parent dashboard."""
    if not config.S3_BUCKET:
        return []
    with get_db() as session:
        rows = session.execute(
            select(
                DashboardPublication.dashboard_slug,
                DashboardPublication.publication_id,
                Dashboard.title,
                Dashboard.cron_schedule,
                Dashboard.cron_timeout,
                Dashboard.cron_enabled,
            )
            .join(Dashboard, Dashboard.slug == DashboardPublication.dashboard_slug)
            .where(
                DashboardPublication.snapshot_has_cron,
                DashboardPublication.unpublished_at.is_(None),
                DashboardPublication.refresh_paused_at.is_(None),
            )
            .order_by(DashboardPublication.dashboard_slug, DashboardPublication.publication_id)
        ).all()

    tasks = []
    for slug, pub_id, title, schedule, timeout, enabled in rows:
        prefix = f"{slug}/{pub_id}/"
        tasks.append({
            "slug": f"{slug}-{pub_id}",
            "title": title,
            "tier": "publication",
            "source": "s3-publication",
            "path": prefix,
            "cron_path": f"{prefix}cron.py",
            "enabled": enabled,
            "timeout": timeout,
            "schedule": schedule,
            "batch": PUBLICATION_BATCH,
            "publication_id": pub_id,
            "dashboard_slug": slug,
        })
    return tasks


def backfill_cron_metadata(session: Session, download: Callable[[str], bytes | None]) -> int:
    """One-time: copy schedule/timeout/enabled from each has_cron dashboard's S3 APP.md into its row."""
    updated = 0
    for dashboard in session.scalars(select(Dashboard).where(Dashboard.has_cron)):
        raw = download(f"{dashboard.slug}/APP.md")
        if raw is None:
            continue
        meta = parse_frontmatter_text(raw.decode())
        dashboard.cron_schedule = SCHEDULE_PRESETS.get(get_schedule(meta), SCHEDULE_PRESETS["daily"])
        dashboard.cron_timeout = get_timeout(meta)
        dashboard.cron_enabled = is_enabled(meta)
        updated += 1
    return updated


def run_cron_backfill() -> int:
    """One-time operator entry point: backfill cron metadata from S3 APP.md, committing on success."""
    with get_db() as session:
        return backfill_cron_metadata(session, s3.interactive.download)


def discover_system_tasks() -> list[dict]:
    """Tâches du dossier cron/, leur activation stockée l'emportant sur leur front-matter."""
    tasks = discover_from_dir(config.CRON_DIR, "CRON.md", "system")
    stored = stored_task_states()
    for task in tasks:
        task["enabled"] = stored.get(task["slug"], task["enabled"])
    return tasks


def discover_cron_tasks() -> list[dict]:
    """Discover all cron tasks: system → app → publication."""
    tasks = discover_system_tasks()
    tasks += discover_from_s3()
    tasks += discover_publications()
    return tasks


def discover_by_slug() -> dict[str, dict]:
    # Why: discovery order (system → app → publication) means an app slug of shape
    # "{dashboard}-{6 chars}" would shadow a same-named publication composite. Risk is
    # near-zero (would require an app slug to collide with a real publication id);
    # documented here so future readers know first-match-wins is intentional.
    tasks: dict[str, dict] = {}
    for task in discover_cron_tasks():
        tasks.setdefault(task["slug"], task)
    return tasks


def find_task(slug: str) -> dict | None:
    return discover_by_slug().get(slug)


def s3_map(function: Callable, items: Iterable) -> list:
    """Appels S3 en parallèle sur un pool borné ; la première exception remonte, comme en séquentiel."""
    with ThreadPoolExecutor(max_workers=S3_WORKERS) as pool:
        return list(pool.map(function, items))


def read_cron_script(task: dict) -> str | None:
    """Return the cron.py source for a task — from S3 for app tasks, else the local file."""
    if task.get("source") == "s3":
        content = s3.interactive.download(task["cron_path"])
        return content.decode(errors="replace") if content is not None else None
    path = Path(task["cron_path"])
    return path.read_text() if path.exists() else None


def facade_violations_by_slug(tasks: list[dict]) -> dict[str, list[str]]:
    """Modules applicatifs importés hors de la façade par les cron.py de tableaux de bord."""
    found = {}
    # Why: les crons système (config.CRON_DIR) sont du code applicatif, pas des tableaux de bord —
    # la façade ne les contraint pas.
    dashboards = [t for t in tasks if t.get("source") in ("s3", "s3-publication")]
    for task, source in zip(dashboards, s3_map(read_cron_script, dashboards), strict=True):
        if source is None:
            continue
        try:
            violations = facade_imports.facade_violations(source)
        # Why: un cron.py illisible échouera à l'exécution ; la découverte, elle, doit continuer.
        except SyntaxError:
            logger.warning("cron %s: cron.py unparsable, facade not checked", sanitize_for_log(task["slug"]))
            continue
        if violations:
            found[task["slug"]] = violations
    return found


def log_facade_violations(slug: str, script: Path) -> None:
    """Le cron.py est déjà sur disque au moment de l'exécution : le lire ne coûte aucun appel S3."""
    try:
        violations = facade_imports.facade_violations(script.read_text(errors="replace"))
    except (SyntaxError, OSError) as e:
        logger.debug("cron %s: facade not checked (%s)", sanitize_for_log(slug), e)
        return
    if violations:
        logger.warning("cron %s imports outside the facade: %s", sanitize_for_log(slug), ", ".join(violations))


def last_reported_slugs() -> list[str] | None:
    """Ensemble signalé au dernier passage, ou None quand rien n'a encore été journalisé."""
    try:
        with get_db() as session:
            state = session.get(FacadeAuditState, 1)
            return state.slugs if state else None
    except SQLAlchemyError as e:
        logger.warning("audit façade : lecture de l'état précédent impossible (%s)", e)
        return None


def record_reported_slugs(slugs: list[str]) -> None:
    """Un état non écrit ne fait que réémettre l'alerte demain : il ne doit pas faire échouer l'audit."""
    try:
        with get_db() as session:
            session.merge(FacadeAuditState(id=1, slugs=slugs, reported_at=utcnow()))
    except SQLAlchemyError as e:
        logger.warning("audit façade : état non enregistré, l'alerte repartira au prochain passage (%s)", e)


# Why: un canal où le même message revient tous les jours cesse d'être lu, et ce sont les échecs des crons
# et du runner qui s'y noient. Seul un changement de la liste vaut une alerte.
def report_facade_violations(tasks: list[dict], notify: bool) -> dict[str, list[str]]:
    """En observation : journalise, et n'alerte que quand l'ensemble des non conformes change."""
    found = facade_violations_by_slug(tasks)
    for slug, modules in sorted(found.items()):
        logger.warning("cron %s imports outside the facade: %s", sanitize_for_log(slug), ", ".join(modules))
    if not notify:
        return found
    slugs = sorted(found)
    known = last_reported_slugs()
    if known is not None and sorted(known) == slugs:
        return found
    if slugs:
        listing = "\n".join(f"• `{slug}` — {', '.join(modules)}" for slug, modules in sorted(found.items()))
        alerts.notify_alert_channel(
            f":warning: *{len(found)} tableau(x) de bord importent hors de `{facade_imports.FACADE}`*\n"
            f"Observation : la planification n'est pas encore refusée.\n{listing}"
        )
    elif known:
        alerts.notify_alert_channel(
            f":white_check_mark: *Plus aucun tableau de bord n'importe hors de `{facade_imports.FACADE}`.*"
        )
    record_reported_slugs(slugs)
    return found


def prepare_s3_workdir(store: S3Store, store_relative_prefix: str, label: str) -> tuple[Path, dict[str, str]]:
    safe_label = re.sub(r"[^a-zA-Z0-9_-]", "", label) or "task"
    workdir = Path(tempfile.mkdtemp(prefix=f"cron-{safe_label}-"))

    def fetch(entry: dict) -> tuple[str, str] | None:
        local_name = entry["path"][len(store_relative_prefix) :]
        local_file = (workdir / local_name).resolve()
        if not local_file.is_relative_to(workdir.resolve()):
            return None
        # Why: sur disque dès le téléchargement — tout garder jusqu'à la fin laissait 470 Mo au parent
        # après une publication de 236 Mo, jamais rendus au système, et le conteneur du lot était tué.
        content = store.download(entry["path"])
        if content is None:
            return None
        local_file.parent.mkdir(parents=True, exist_ok=True)
        local_file.write_bytes(content)
        return local_name, hashlib.md5(content, usedforsecurity=False).hexdigest()

    try:
        entries = [
            entry
            for entry in store.list_files(store_relative_prefix)
            if entry["path"][len(store_relative_prefix) :] and ".." not in entry["path"][len(store_relative_prefix) :]
        ]
        pre_hashes = dict(filter(None, s3_map(fetch, entries)))
    # Why: the caller only learns the workdir on return — on failure, nobody else can remove it.
    except BaseException:
        remove_workdir(workdir)
        raise
    return workdir, pre_hashes


def upload_s3_results(
    store: S3Store, store_relative_prefix: str, label: str, workdir: Path, pre_hashes: dict[str, str]
):
    workdir_resolved = workdir.resolve()
    files = [path for path in workdir.rglob("*") if path.is_file() and path.resolve().is_relative_to(workdir_resolved)]

    def upload_if_changed(path: Path) -> bool:
        rel = str(path.relative_to(workdir))
        content = path.read_bytes()
        if pre_hashes.get(rel) == hashlib.md5(content, usedforsecurity=False).hexdigest():
            return False
        store.upload(f"{store_relative_prefix}{rel}", content)
        return True

    uploaded = sum(s3_map(upload_if_changed, files))
    if uploaded:
        logger.info(
            "Cron upload %s: %d uploaded, %d unchanged",
            sanitize_for_log(label),
            uploaded,
            len(files) - uploaded,
        )


def combine_output(stdout: str, stderr: str) -> str:
    """La fin des deux flux dans la limite de MAX_OUTPUT_SIZE, stderr gardant la moitié du budget."""
    if not stderr:
        return stdout[-MAX_OUTPUT_SIZE:]
    separator = "\n--- stderr ---\n"
    # Why: ce qui explique un échec est à la fin — la stacktrace pour stderr, les dernières
    # lignes exécutées pour stdout.
    tail = (separator + stderr[-(MAX_OUTPUT_SIZE // 2) :])[-MAX_OUTPUT_SIZE:]
    budget = MAX_OUTPUT_SIZE - len(tail)
    return (stdout[-budget:] if budget else "") + tail


def drain_task_stream(pipe, slug: str, stream: str) -> str:
    """Log every line as the task emits it; keep only the tail that fits the run's output budget."""
    kept = collections.deque()
    size = 0
    lines = 0
    for raw in pipe:
        line = raw.rstrip("\n")
        lines += 1
        # Why: une tâche qui déraille en imprimant des millions de lignes paierait son bruit en
        # ingestion Datadog ; le run en garde la fin, les logs en gardent le début.
        if lines <= MAX_LOGGED_LINES:
            logger.info(
                "%s",
                # Why: ces lignes partent dans Datadog ; une erreur SQL y recopie les valeurs de la ligne
                # en cause. La sortie gardée en base, d'accès restreint, reste complète.
                re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?<=Failing row contains )\(.*\)", "***", sanitize_for_log(line)),
                extra={"cron.task.name": sanitize_for_log(slug), "cron.task.stream": stream},
            )
        kept.append(line)
        size += len(line) + 1
        while size > MAX_OUTPUT_SIZE // 2:
            size -= len(kept.popleft()) + 1
    if lines > MAX_LOGGED_LINES:
        logger.warning(
            "cron %s: %s tronqué, %d lignes non journalisées",
            sanitize_for_log(slug),
            stream,
            lines - MAX_LOGGED_LINES,
        )
    return "\n".join(kept)


def collect_task_stream(pipe, slug: str, stream: str, collected: dict[str, str]) -> None:
    """Draine un tuyau ; le dépôt du résultat vaut preuve que le drainage est allé jusqu'à l'EOF."""
    collected[stream] = drain_task_stream(pipe, slug, stream)


def drained(thread: threading.Thread, collected: dict[str, str], slug: str, stream: str) -> str:
    """Ce qu'un drainage a collecté, sans jamais attendre plus que le délai de grâce."""
    # Why: un descendant qui a hérité des tuyaux les garde ouverts après la mort de la tâche ; sans
    # borne, l'attente de l'EOF fige le lot entier bien au-delà du timeout.
    thread.join(timeout=5)
    if thread.is_alive():
        logger.warning("cron %s: %s toujours ouvert après la fin de la tâche", sanitize_for_log(slug), stream)
    return collected.get(stream, "")


def run_task_process(command: list[str], cwd: str, env: dict, timeout: int, slug: str) -> tuple[int | None, str, str]:
    """Run a task with its output streamed to the container logs; returncode is None on timeout."""
    # Why: pas de `with` sur le Popen — sa sortie de bloc ferme les tuyaux, et ce close() réclame le
    # verrou que le thread de drainage détient pendant sa lecture bloquée. Le conteneur y reste.
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    # Why: le pgid se lit tant que la tâche n'est pas moissonnée — après le `wait()`, le pid peut
    # désigner un groupe sans rapport et le SIGKILL partirait à côté.
    pgid = os.getpgid(process.pid)
    collected: dict[str, str] = {}
    # Why: des threads daemon, jamais un pool — à la sortie de l'interpréteur, un drainage coincé sur
    # un tuyau qu'aucun EOF ne viendra fermer retiendrait indéfiniment un thread non daemon.
    out = threading.Thread(target=collect_task_stream, args=(process.stdout, slug, "stdout", collected), daemon=True)
    err = threading.Thread(target=collect_task_stream, args=(process.stderr, slug, "stderr", collected), daemon=True)
    out.start()
    err.start()

    try:
        returncode = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        returncode = None
    # Why: même une tâche qui réussit peut laisser un processus d'arrière-plan tenant les tuyaux ;
    # tuer le groupe dans tous les cas est la seule façon de rendre un EOF aux drainages.
    kill_process_group(pgid, process)
    if returncode is None:
        process.wait()

    stdout = drained(out, collected, slug, "stdout")
    stderr = drained(err, collected, slug, "stderr")
    if len(collected) == 2:
        # Why: un tuyau qu'un drainage lit encore ne se ferme pas — on abandonne ses descripteurs,
        # ils partiront avec le processus plutôt que de le figer.
        process.stdout.close()
        process.stderr.close()
    return returncode, stdout, stderr


def kill_process_group(pgid: int, process: subprocess.Popen) -> None:
    """Tue la tâche et sa descendance — `process.kill()` laisserait les petits-enfants tourner."""
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError, PermissionError:
        process.kill()


def run_task_and_publications(slug: str, trigger: str = "manual") -> list[dict]:
    """Rejoue une tâche puis, si c'est un tableau de bord, ses publications — sur une seule découverte."""
    started_at = utcnow()
    try:
        tasks = discover_by_slug()
    except (ClientError, BotoCoreError) as e:
        # Why: la découverte liste S3. Hors de tout try, une secousse tuait le conteneur sans
        # laisser la moindre ligne en base — un run lancé dont rien ne revient jamais.
        logger.exception("cron %s : découverte S3 impossible", sanitize_for_log(slug))
        return [record_unexpected_failure(slug, started_at, e, trigger)]
    slugs = [slug]
    if tasks.get(slug, {}).get("source") == "s3":
        slugs += [pub for pub, task in tasks.items() if task.get("dashboard_slug") == slug]
    return [run_discovered(each, tasks.get(each), trigger) for each in slugs]


def run_discovered(slug: str, task: dict | None, trigger: str) -> dict:
    if not task:
        return {
            "slug": slug,
            "status": "failure",
            "output": f"cron task not found: {slug}",
            "duration_ms": 0,
            "started_at": utcnow(),
            "finished_at": utcnow(),
        }
    started_at = utcnow()
    try:
        return execute_task(task, trigger)
    except Exception as e:
        # Why: un run manuel qui lève doit laisser la même trace qu'un run planifié.
        logger.exception("cron %s crashed", sanitize_for_log(slug))
        return record_unexpected_failure(slug, started_at, e, trigger)


def execute_task(task: dict, trigger: str = "scheduled", batch_run_id: int | None = None) -> dict:
    """Run an already-discovered task; callers with the task dict skip re-discovery."""
    slug = task["slug"]

    source = task.get("source")
    uses_workdir = source in ("s3", "s3-publication")
    timeout = task["timeout"]
    workdir = None
    problems = []
    keep_outputs = False
    pre_hashes: dict[str, str] = {}
    failures_file = None
    failed_queries = []

    previous_status = last_verdict(slug) if trigger == "scheduled" else None

    started_at = utcnow()
    start_time = time.monotonic()
    status = "failure"
    run_id = open_run(slug, started_at, trigger, batch_run_id)

    # Why: transmission de l'environnement complet au sous-processus, pas une lecture de
    # configuration — seul SCALINGO_API_TOKEN est retiré. Il ouvre `POST /v1/apps/<app>/run`, donc
    # l'exécution de commandes arbitraires en production, et les cron.py de tableaux de bord sont
    # écrits par l'agent et stockés hors dépôt : aucun diff ne les relit.
    env = {k: v for k, v in os.environ.items() if k != "SCALINGO_API_TOKEN"}  # noqa: TID251
    env["PYTHONPATH"] = str(config.BASE_DIR)

    if source == "s3":
        store = s3.interactive
        store_prefix = f"{slug}/"
    elif source == "s3-publication":
        store = s3.publications
        store_prefix = f"{task['dashboard_slug']}/{task['publication_id']}/"
    if uses_workdir:
        env["AUTOMETA_DASHBOARD_SLUG"] = task.get("dashboard_slug", slug)

    try:
        if uses_workdir:
            workdir, pre_hashes = prepare_s3_workdir(store, store_prefix, slug)
            # Why: à côté du dossier de travail, jamais dedans — tout ce qu'il contient part sur S3.
            failures_file = workdir.with_name(f"{workdir.name}.query-failures")
            env["AUTOMETA_QUERY_FAILURES_FILE"] = str(failures_file)
            cron_script = str(workdir / "cron.py")
            log_facade_violations(slug, workdir / "cron.py")
            cwd = str(workdir)
        else:
            cron_script = task["cron_path"]
            cwd = task["path"]

        returncode, stdout, stderr = run_task_process([sys.executable, cron_script], cwd, env, timeout, slug)
        elapsed_ms = int((time.monotonic() - start_time) * 1000)
        finished_at = utcnow()

        if returncode is None:
            stderr = f"{stderr}\nScript timed out after {timeout}s".lstrip()
        if failures_file and failures_file.exists():
            failed_queries = failures_file.read_text(encoding="utf-8").splitlines()
        if failed_queries:
            stderr = f"{stderr}\n{len(failed_queries)} requête(s) en échec, dernière : {failed_queries[-1]}".lstrip()
        output = combine_output(stdout, stderr)
        error = stderr or stdout
        keep_outputs = returncode in (0, PARTIAL_EXIT_CODE)
        if uses_workdir and keep_outputs and workdir:
            if source == "s3-publication":
                problems = publications.exposure_problems(task["dashboard_slug"], variants.folder_files(workdir))
            # Why: un snapshot de publication ne reçoit jamais un fichier qui expose un jeton — la
            # copie publique est refusée, et le snapshot privé reste tel qu'il était.
            if not problems:
                upload_s3_results(store, store_prefix, slug, workdir, pre_hashes)
        clean_exit = DEGRADED_STATUS if failed_queries else "success"
        status = {0: clean_exit, None: "timeout"}.get(returncode, "failure")

    except Exception as e:
        # Why: une exception, quelle qu'elle soit, doit fermer la ligne `running` ouverte plus haut —
        # sinon la tâche passerait pour tuée avec son conteneur.
        logger.exception("cron %s crashed", sanitize_for_log(slug))
        elapsed_ms = int((time.monotonic() - start_time) * 1000)
        finished_at = utcnow()
        status = "failure"
        output = error = combine_output("", f"Error running script: {e}")

    finally:
        if workdir and workdir.exists():
            remove_workdir(workdir)
        if failures_file:
            failures_file.unlink(missing_ok=True)

    run_result = {
        "slug": slug,
        "status": status,
        "output": output,
        "duration_ms": elapsed_ms,
        "started_at": started_at,
        "finished_at": finished_at,
        "failed_queries": len(failed_queries),
    }

    record_run(run_result, trigger, run_id=run_id)

    if trigger == "scheduled":
        notify_cron_status_change(slug, status, previous_status, error, repeat=source == "s3-publication")

    if source == "s3-publication" and keep_outputs:
        try:
            publications.refresh(task["publication_id"], blocked_by=problems)
        except SQLAlchemyError:
            logger.exception("cron %s: publication refresh failed", sanitize_for_log(slug))
    return run_result


def notify_cron_status_change(
    slug: str, status: str, previous_status: str | None, error: str, *, repeat: bool = False
) -> None:
    """Post a Slack alert when a cron breaks (every run if `repeat`, else only newly) or recovers."""
    broke = status in BROKEN_STATUSES and (repeat or previous_status not in BROKEN_STATUSES)
    recovered = status == "success" and previous_status in BROKEN_STATUSES
    if not (broke or recovered):
        return

    if broke:
        message = f":red_circle: *Cron en échec : {slug}* ({status})"
        snippet = redact((error or "").strip())[-500:].replace("```", "ʼʼʼ")
        if snippet:
            message += f"\n```{snippet}```"
    else:
        message = f":large_green_circle: *Cron rétabli : {slug}*"
    if config.BASE_URL:
        message += f"\n<{config.BASE_URL}/cron|Voir les crons>"

    alerts.notify_alert_channel(message)


def record_unexpected_failure(slug: str, started_at: dt.datetime, exc: Exception, trigger: str) -> dict:
    """Enregistre une tâche qui a levé : sans ça, son échec ne laisse aucune trace."""
    finished_at = utcnow()
    result = {
        "slug": slug,
        "status": "failure",
        "output": combine_output("", f"Unexpected error: {exc!r}"),
        "duration_ms": int((finished_at - started_at).total_seconds() * 1000),
        "started_at": started_at,
        "finished_at": finished_at,
    }
    record_run(result, trigger)
    return result


def remove_workdir(workdir: Path) -> None:
    """Un répertoire qui survit à sa suppression recrée la fuite que le nettoyage devait fermer."""
    shutil.rmtree(workdir, ignore_errors=True)
    if workdir.exists():
        logger.warning("cron : répertoire de travail non supprimé (%s)", workdir)


def open_run(slug: str, started_at: dt.datetime, trigger: str, batch_run_id: int | None) -> int | None:
    """Ligne `running` écrite avant la tâche : un conteneur tué pendant son exécution la laisse ouverte."""
    try:
        with get_db() as session:
            run = CronRun(
                app_slug=slug, started_at=started_at, status="running", trigger=trigger, batch_run_id=batch_run_id
            )
            session.add(run)
            session.flush()
            return run.id
    except Exception:
        # Why: best-effort comme record_run ; sans ligne ouverte, record_run en insère une à la fin.
        logger.exception("failed to open cron run")
        return None


def record_run(result: dict, trigger: str, run_id: int | None = None, batch_run_id: int | None = None):
    fields = {
        "finished_at": result["finished_at"],
        "status": result["status"],
        "output": redact(result["output"]) if result["output"] else result["output"],
        "duration_ms": result["duration_ms"],
    }
    try:
        with get_db() as session:
            run = session.get(CronRun, run_id) if run_id else None
            if run is None:
                run = CronRun(
                    app_slug=result["slug"], started_at=result["started_at"], trigger=trigger, batch_run_id=batch_run_id
                )
                session.add(run)
            for name, value in fields.items():
                setattr(run, name, value)
    except Exception:
        # Why: recording is best-effort; a DB error must not crash the cron runner.
        logger.exception("failed to record cron run")


def open_batch_run(batch: str) -> int | None:
    """Ouvre le passage d'un lot, après avoir déclaré interrompu le précédent s'il n'a jamais écrit sa fin."""
    alert = None
    try:
        with get_db() as session:
            last, before = (
                session.scalars(
                    select(CronBatchRun)
                    .where(CronBatchRun.batch == batch)
                    .order_by(CronBatchRun.started_at.desc(), CronBatchRun.id.desc())
                    .limit(2)
                ).all()
                + [None, None]
            )[:2]
            if last and last.status == "running":
                last.status = "interrupted"
                orphans = session.scalars(
                    select(CronRun).where(CronRun.batch_run_id == last.id, CronRun.status == "running")
                ).all()
                for run in orphans:
                    run.status = "interrupted"
                if not (before and before.status == "interrupted"):
                    during = ", ".join(f"`{run.app_slug}`" for run in orphans) or "entre deux tâches"
                    alert = (
                        f":skull: *Lot `{batch}` interrompu* — démarré le {last.started_at:%d/%m à %H:%M} UTC, "
                        f"conteneur arrêté pendant {during}. Pas d'autre alerte tant qu'il le reste."
                    )
            run = CronBatchRun(batch=batch, started_at=utcnow(), status="running")
            session.add(run)
            session.flush()
            batch_run_id = run.id
    except Exception:
        # Why: best-effort — la base injoignable ne doit pas empêcher le lot de tourner.
        logger.exception("failed to open cron batch run")
        return None
    if alert:
        alerts.notify_alert_channel(alert)
    return batch_run_id


def close_batch_run(batch_run_id: int | None, status: str) -> None:
    """Écrit la fin d'un lot, et annonce le rétablissement d'un lot jusque-là interrompu."""
    if batch_run_id is None:
        return
    try:
        with get_db() as session:
            run = session.get(CronBatchRun, batch_run_id)
            run.status = status
            run.finished_at = utcnow()
            previous = session.scalar(
                select(CronBatchRun.status)
                .where(CronBatchRun.batch == run.batch, CronBatchRun.id != run.id)
                .order_by(CronBatchRun.started_at.desc(), CronBatchRun.id.desc())
                .limit(1)
            )
            batch = run.batch
    except Exception:
        # Why: best-effort — l'écriture de la fin ne doit pas faire échouer un lot qui a tourné.
        logger.exception("failed to close cron batch run")
        return
    if previous == "interrupted":
        alerts.notify_alert_channel(f":large_green_circle: *Lot `{batch}` rétabli* — allé au bout sans interruption.")


def displayed_status(run: dict, timeout: int) -> str:
    """Une ligne `running` plus vieille que son délai maximal est celle d'un conteneur tué."""
    if run["status"] == "running" and utcnow() - run["started_at"] > dt.timedelta(seconds=timeout):
        return "interrupted"
    return run["status"]


def purge_cron_history() -> None:
    """Vide la sortie des runs de plus de 30 jours — c'est elle qui pèse — et supprime ce qui a plus d'un an."""
    now = utcnow()
    with get_db() as session:
        session.execute(
            update(CronRun)
            .where(CronRun.started_at < now - dt.timedelta(days=30), CronRun.output.is_not(None))
            .values(output=None)
        )
        session.execute(delete(CronRun).where(CronRun.started_at < now - dt.timedelta(days=365)))
        session.execute(delete(CronBatchRun).where(CronBatchRun.started_at < now - dt.timedelta(days=365)))


def get_last_batch_runs() -> dict[str, dict]:
    """Dernier passage de chaque lot."""
    stmt = (
        select(CronBatchRun.batch, CronBatchRun.started_at, CronBatchRun.finished_at, CronBatchRun.status)
        .distinct(CronBatchRun.batch)
        .order_by(CronBatchRun.batch, CronBatchRun.started_at.desc(), CronBatchRun.id.desc())
    )
    try:
        with get_db() as session:
            return {row.batch: row._asdict() for row in session.execute(stmt)}
    except Exception:
        # Why: reading history is best-effort; a DB error must not crash the caller.
        logger.exception("failed to read cron batch runs")
        return {}


def _run_to_dict(run: CronRun) -> dict:
    return {
        "id": run.id,
        "app_slug": run.app_slug,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "status": run.status,
        "output": run.output,
        "duration_ms": run.duration_ms,
        "trigger": run.trigger,
    }


def get_last_runs(slug: str | None = None) -> dict[str, dict]:
    """Latest run per app slug, without the output text."""
    stmt = (
        select(
            CronRun.id,
            CronRun.app_slug,
            CronRun.started_at,
            CronRun.finished_at,
            CronRun.status,
            CronRun.duration_ms,
            CronRun.trigger,
        )
        .distinct(CronRun.app_slug)
        .order_by(CronRun.app_slug, CronRun.started_at.desc(), CronRun.id.desc())
    )
    if slug:
        stmt = stmt.where(CronRun.app_slug == slug)
    try:
        with get_db() as session:
            return {row.app_slug: row._asdict() for row in session.execute(stmt)}
    except Exception:
        # Why: reading history is best-effort; a DB error must not crash the caller.
        logger.exception("failed to read cron runs")
        return {}


# Why: un passage sauté pour budget (0 ms) ou un échec rapide reclasserait léger un TDB lourd,
# qui pourrait alors tourner à côté de deux autres lourds.
def last_success_durations() -> dict[str, int]:
    """Durée du dernier passage réussi de chaque tâche."""
    stmt = (
        select(CronRun.app_slug, CronRun.duration_ms)
        .where(CronRun.status == "success")
        .distinct(CronRun.app_slug)
        .order_by(CronRun.app_slug, CronRun.started_at.desc(), CronRun.id.desc())
    )
    try:
        with get_db() as session:
            return {slug: duration or 0 for slug, duration in session.execute(stmt)}
    except SQLAlchemyError as e:
        logger.warning("cron : durées des passages illisibles, lot sans couloir lourd (%s)", e)
        return {}


def last_verdict(slug: str) -> str | None:
    """Statut du dernier run hors `degraded`, qui n'ouvre ni ne clôt une panne."""
    stmt = (
        select(CronRun.status)
        .where(CronRun.app_slug == slug, CronRun.status != DEGRADED_STATUS)
        .order_by(CronRun.started_at.desc(), CronRun.id.desc())
        .limit(1)
    )
    try:
        with get_db() as session:
            return session.scalar(stmt)
    except SQLAlchemyError as e:
        logger.warning("cron %s : historique illisible, pas d'alerte de transition (%s)", sanitize_for_log(slug), e)
        return None


def get_app_runs(slug: str, limit: int = 20) -> list[dict]:
    try:
        with get_db() as session:
            rows = session.scalars(
                select(CronRun).where(CronRun.app_slug == slug).order_by(CronRun.started_at.desc()).limit(limit)
            ).all()
            return [_run_to_dict(row) for row in rows]
    except Exception:
        # Why: reading history is best-effort; a DB error must not crash the caller.
        logger.exception("failed to read app runs")
        return []


def facade_audit() -> list[str]:
    """Mesure la migration vers la façade : combien de TDB tournent, combien restent à migrer."""
    with get_db() as session:
        active = session.scalar(select(func.count()).select_from(Dashboard).where(~Dashboard.is_archived))
    found = facade_violations_by_slug(discover_cron_tasks())
    lines = [f"{active} tableaux de bord actifs, {len(found)} importent hors de {facade_imports.FACADE}."]
    lines += [f"  {slug:30s} {', '.join(modules)}" for slug, modules in sorted(found.items())]
    return lines


def script_hosts_audit() -> list[str]:
    """Pages des TDB actifs qui chargent un script que la CSP refuse : chacune est une page cassée."""
    with get_db() as session:
        slugs = session.scalars(select(Dashboard.slug).where(~Dashboard.is_archived)).all()
    listings = s3_map(lambda slug: s3.interactive.list_files(f"{slug}/"), slugs)
    pages = [
        f["path"] for files in listings for f in files if f["path"].lower().endswith(script_hosts.CHECKED_SUFFIXES)
    ]
    found = {}
    for path, content in zip(pages, s3_map(s3.interactive.download, pages), strict=True):
        if content and (blocked := script_hosts.script_host_violations(content.decode(errors="replace"))):
            found[path] = blocked
    lines = [f"{len(slugs)} tableaux de bord actifs, {len(found)} pages chargent un script hors des sites autorisés."]
    lines += [f"  {path:50s} {', '.join(blocked)}" for path, blocked in sorted(found.items())]
    return lines


def run_in_lanes(tasks: list[dict], durations: dict[str, int], workers: int, run: Callable[[dict], None]) -> None:
    """Les tâches lourdes passent dans deux couloirs au plus ; chaque guichet libre prend la tâche suivante."""
    ordered = sorted(tasks, key=lambda task: durations.get(task["slug"], 0), reverse=True)
    # Why: une tâche de plus d'une minute la veille charge assez sa source (Metabase, bases) pour
    # qu'on n'en lance jamais plus de deux à la fois — l'équipe s'en sert déjà dès 8 h.
    split = sum(durations.get(task["slug"], 0) > 60_000 for task in tasks)
    heavy, light = collections.deque(ordered[:split]), collections.deque(ordered[split:])

    def drain(*queues: collections.deque) -> None:
        for queue in queues:
            while True:
                try:
                    task = queue.popleft()
                except IndexError:
                    break
                run(task)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        heavy_lanes = min(2, workers)
        lanes = [pool.submit(drain, heavy, light) for _ in range(heavy_lanes)]
        lanes += [pool.submit(drain, light) for _ in range(workers - heavy_lanes)]
        for lane in lanes:
            lane.result()


def error_kind(result: dict) -> str:
    """Type d'erreur d'un run en échec : le nom de la dernière exception de sa sortie, sinon son statut."""
    if result["status"] == "timeout":
        return "timeout"
    names = re.findall(r"^([\w.]*(?:Error|Exception|Timeout))\b", result.get("output") or "", re.MULTILINE)
    return names[-1] if names else "sortie en erreur"


def failing_since(slugs: list[str]) -> dict[str, dt.datetime]:
    """Premier échec de la série en cours de chaque tâche, c'est-à-dire depuis son dernier succès."""
    last_success = (
        select(CronRun.app_slug, func.max(CronRun.started_at).label("at"))
        .where(CronRun.app_slug.in_(slugs), CronRun.status == "success")
        .group_by(CronRun.app_slug)
        .subquery()
    )
    stmt = (
        select(CronRun.app_slug, func.min(CronRun.started_at))
        .outerjoin(last_success, last_success.c.app_slug == CronRun.app_slug)
        .where(
            CronRun.app_slug.in_(slugs),
            CronRun.status.in_(BROKEN_STATUSES),
            or_(last_success.c.at.is_(None), CronRun.started_at > last_success.c.at),
        )
        .group_by(CronRun.app_slug)
    )
    try:
        with get_db() as session:
            return dict(session.execute(stmt).all())
    except SQLAlchemyError as e:
        logger.warning("cron : historique des échecs illisible, récapitulatif sans ancienneté (%s)", e)
        return {}


def unfinished_elsewhere(batch: str) -> tuple[list[tuple[str, dt.datetime]], list[dict]]:
    """Les autres lots et les tâches encore `running` depuis moins de deux jours : au-delà, un vestige."""
    since = utcnow() - dt.timedelta(days=2)
    try:
        with get_db() as session:
            batches = session.execute(
                select(CronBatchRun.batch, CronBatchRun.started_at)
                .where(CronBatchRun.status == "running", CronBatchRun.batch != batch, CronBatchRun.started_at >= since)
                .order_by(CronBatchRun.started_at)
            ).all()
            runs = session.execute(
                select(CronRun.app_slug, CronRun.status, CronRun.started_at)
                .where(CronRun.status == "running", CronRun.started_at >= since)
                .order_by(CronRun.started_at)
            ).all()
    except SQLAlchemyError as e:
        logger.warning("cron : lignes `running` illisibles, récapitulatif sans elles (%s)", e)
        return [], []
    return [tuple(row) for row in batches], [dict(row._mapping) for row in runs]


def degraded_section(results: list[dict]) -> str:
    """Les runs sortis sans erreur malgré des requêtes en échec : leurs fichiers sont peut-être périmés."""
    degraded = [result for result in results if result["status"] == DEGRADED_STATUS]
    if not degraded:
        return ""
    lines = "\n".join(f"• `{result['slug']}` — {result['failed_queries']} requête(s) en échec" for result in degraded)
    return f"\n:warning: {len(degraded)} dégradée(s), fichiers conservés :\n{lines}"


def unfinished_section(batch: str, timeouts: dict[str, int]) -> str:
    """Ce qui n'a pas écrit sa fin : c'est ainsi qu'un conteneur tué se voit le jour même."""
    batches, runs = unfinished_elsewhere(batch)
    lines = [f"• lot `{name}` depuis le {started_at:%d/%m à %H:%M} UTC" for name, started_at in batches]
    for run in runs:
        killed = displayed_status(run, timeouts.get(run["app_slug"], DEFAULT_TIMEOUT)) == "interrupted"
        state = "délai dépassé, conteneur probablement tué" if killed else "en cours"
        lines.append(f"• tâche `{run['app_slug']}` depuis le {run['started_at']:%d/%m à %H:%M} UTC — {state}")
    return "\n:warning: Sans fin écrite :\n" + "\n".join(lines) if lines else ""


# Why: une alerte au premier échec, puis plus rien, laissait une vingtaine de TDB en panne sans
# suivi. Un message par matin redonne la liste entière, avec la durée du lot pour en suivre la marge.
def notify_batch_summary(
    batch: str, results: list[dict], elapsed: float, budget: int | None, workers: int, timeouts: dict[str, int]
) -> None:
    """Récapitulatif du lot : durée, marge, tâches en échec (ancienneté, type d'erreur), dégradées, sans fin écrite."""
    failed = [result for result in results if result["status"] in BROKEN_STATUSES]
    since = failing_since([result["slug"] for result in failed])
    usage = f" ({elapsed / budget:.0%} du budget de {budget // 60} min)" if budget else ""
    message = (
        f":clipboard: *Lot `{batch}`* — {len(results)} tâche(s) en {elapsed / 60:.0f} min{usage}, "
        f"{workers} guichet(s).\n"
    )
    unfinished = degraded_section(results) + unfinished_section(batch, timeouts)
    if not failed:
        alerts.notify_alert_channel(message + ":white_check_mark: Aucune en échec." + unfinished)
        return
    failed.sort(key=lambda result: since.get(result["slug"], result["started_at"]))
    listing = "\n".join(
        f"• `{result['slug']}` — {error_kind(result)}, "
        f"depuis le {since.get(result['slug'], result['started_at']):%d/%m}"
        for result in failed
    )
    if config.BASE_URL:
        listing += f"\n<{config.BASE_URL}/cron|Voir les crons>"
    alerts.notify_alert_channel(f"{message}:red_circle: {len(failed)} en échec :\n{listing}{unfinished}")


def run_all(dry_run: bool = False, *, batch: str, budget: int | None = None, workers: int = 1) -> list[dict]:
    """Run the enabled tasks of one batch that are due today, within an optional time budget."""
    try:
        tasks = discover_cron_tasks()
    except (ClientError, BotoCoreError, SQLAlchemyError) as e:
        # Why: la découverte des tableaux de bord lit S3 *et* la base ; une panne de l'une ou de
        # l'autre ne prive que les tableaux de bord. Les tâches système, elles, peuvent tourner —
        # mais l'amputation doit s'annoncer, une seule fois : par le lot qui perd tout.
        logger.exception("cron : découverte des tableaux de bord impossible (lot %s)", sanitize_for_log(batch))
        if batch == DASHBOARD_BATCH:
            alerts.notify_alert_channel(
                f":red_circle: *Lot `{batch}` vide* — découverte impossible ({e.__class__.__name__}). "
                "Aucun tableau de bord ni publication n'est rafraîchi aujourd'hui."
            )
        tasks = discover_system_tasks()
    results = []
    due = []
    started = time.monotonic()
    dropped = []
    if not dry_run:
        batch_run_id = open_batch_run(batch)

    for task in tasks:
        if task["batch"] != batch:
            if dry_run:
                logger.info("SKIP %s (batch %s)", task["slug"], task["batch"])
            continue

        if not task["enabled"]:
            if dry_run:
                logger.info("SKIP %s (disabled)", task["slug"])
            continue

        if not (is_due(task["schedule"], batch) or missed_last_due(task, batch)):
            if dry_run:
                logger.info("SKIP %s (schedule: %s, not due)", task["slug"], task["schedule"])
            continue

        if dry_run:
            logger.info(
                "WOULD RUN %s [%s] (timeout: %ss)",
                task["slug"],
                task["schedule"],
                task["timeout"],
            )
            continue

        due.append(task)

    def run(task: dict) -> None:
        if budget and time.monotonic() - started >= budget:
            dropped.append(task["slug"])
            now = utcnow()
            record_run(
                {
                    "slug": task["slug"],
                    "status": "skipped",
                    "output": f"Lot {batch} au-delà de son budget de {budget}s",
                    "duration_ms": 0,
                    "started_at": now,
                    "finished_at": now,
                },
                "scheduled",
                batch_run_id=batch_run_id,
            )
            return

        started_at = utcnow()
        try:
            result = execute_task(task, trigger="scheduled", batch_run_id=batch_run_id)
        except Exception as e:
            # Why: une tâche qui lève ne doit pas priver les suivantes du lot de leur exécution.
            logger.exception("cron %s crashed", sanitize_for_log(task["slug"]))
            result = record_unexpected_failure(task["slug"], started_at, e, "scheduled")
        logger.info(
            "cron.task",
            extra={
                "cron.task.name": task["slug"],
                "cron.task.status": result["status"],
                "cron.task.duration": result["duration_ms"],
            },
        )
        results.append(result)

    if due:
        run_in_lanes(due, last_success_durations(), workers, run)

    if dropped:
        logger.warning("cron : lot %s amputé de %d tâche(s)", sanitize_for_log(batch), len(dropped))
        alerts.notify_alert_channel(
            f":hourglass: *Lot `{batch}` au-delà de son budget de {budget}s* — "
            f"{len(dropped)} tâche(s) non exécutée(s) : " + ", ".join(f"`{slug}`" for slug in dropped)
        )

    if batch in (DASHBOARD_BATCH, PUBLICATION_BATCH) and results:
        timeouts = {task["slug"]: task["timeout"] for task in tasks}
        notify_batch_summary(batch, results, time.monotonic() - started, budget, workers, timeouts)

    if not dry_run:
        close_batch_run(batch_run_id, "over_budget" if dropped else "finished")
    return results


def positive_int(value: str) -> int:
    """Un budget ou un nombre de guichets nul passerait pour « sans limite » ou ne lancerait rien : on le refuse."""
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("doit être un entier positif")
    return number


def main():
    setup_logging(level=logging.DEBUG if config.DEBUG else logging.INFO)
    parser = argparse.ArgumentParser(description="Run cron tasks")
    parser.add_argument("--app", help="Run a specific task by slug (ignores schedule)")
    parser.add_argument("--batch", help="Batch to run")
    parser.add_argument("--list", action="store_true", help="List all discovered cron tasks")
    parser.add_argument("--dry-run", action="store_true", help="Show what would run without executing")
    parser.add_argument("--facade-audit", action="store_true", help="Count dashboards importing outside the facade")
    parser.add_argument("--script-audit", action="store_true", help="List dashboard pages loading a forbidden script")
    parser.add_argument("--budget", type=positive_int, help="Durée maximale du lot, en secondes")
    parser.add_argument("--workers", type=positive_int, default=1, help="Tâches du lot exécutées en même temps")
    args = parser.parse_args()

    if not (args.facade_audit or args.script_audit or args.list or args.app or args.batch):
        parser.error("--batch is required unless --list, --app, --facade-audit or --script-audit is given")

    if args.facade_audit or args.script_audit:
        for line in facade_audit() if args.facade_audit else script_hosts_audit():
            print(line)
        return

    if args.list:
        tasks = discover_cron_tasks()
        if not tasks:
            print("No cron tasks found.")
            return
        for task in tasks:
            status = "enabled" if task["enabled"] else "DISABLED"
            sched = task["schedule"]
            tier = task["tier"]
            print(f"  {task['slug']:30s} [{status}] {sched:8s} {tier:6s} {task['batch']:8s} {task['cron_path']}")
        return

    if args.app:
        print(f"Running cron for {args.app}...")
        for result in run_task_and_publications(args.app, trigger="manual"):
            print(f"  {result['slug']}: {result['status']} ({result['duration_ms']}ms)")
            if result["output"]:
                print(result["output"])
        return

    print("Running all cron tasks...")
    results = run_all(dry_run=args.dry_run, batch=args.batch, budget=args.budget, workers=args.workers)
    if not args.dry_run:
        counts = collections.Counter(r["status"] for r in results)
        ok, degraded = counts["success"], counts[DEGRADED_STATUS]
        print(f"Done: {ok} succeeded, {degraded} degraded, {len(results) - ok - degraded} failed")


if __name__ == "__main__":
    main()
