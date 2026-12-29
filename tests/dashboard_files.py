"""Un petit tableau de bord servi depuis S3, pour les parcours qui en changent les fichiers."""

import shutil
import uuid
from collections.abc import Iterator

from sqlalchemy import delete

from lib.dashboards import create_dashboard
from web import config, s3
from web.db import get_db
from web.models import Dashboard

INDEX = """<!DOCTYPE html>
<html lang="fr">
<head><meta charset="utf-8"><title>Candidatures</title><link rel="stylesheet" href="style.css"></head>
<body>
<h1>Candidatures</h1>
<label>Département <select id="departement"><option value="">Tous</option><option value="48">Lozère</option></select></label>
<input type="hidden" aria-label="jeton" value="jamais dit"><input aria-label="masqué" value="jamais dit" hidden>
<div role="tablist"><button role="tab" aria-selected="true">Synthèse</button><button role="tab" aria-selected="false">Évolution</button></div>
<p id="picked"></p><p id="version"></p><div class="tall"></div>
<script src="app.js"></script>
</body>
</html>
"""
STYLE = "h1 { color: rgb(0, 0, 145); } .tall { height: 3000px; }"
SCRIPT = """
const tabs = document.querySelectorAll('[role=tab]');
for (const tab of tabs) {
  tab.addEventListener('click', () => { for (const t of tabs) t.setAttribute('aria-selected', String(t === tab)); });
}
document.getElementById('departement').addEventListener('change', (e) => {
  document.getElementById('picked').textContent = `Département ${e.target.value}`;
});
document.getElementById('version').textContent = 'version 1';
fetch('data.json').then((r) => (r.ok ? r.json() : null)).then((data) => {
  if (data) document.getElementById('version').textContent += `, total ${data.total}`;
});
"""


def put(slug: str, files: dict[str, str]) -> None:
    """Écrit des fichiers dans le dossier du tableau, comme l'agent : le watcher les porte sur S3."""
    folder = config.INTERACTIVE_DIR / slug
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (folder / name).write_text(content)


def serve(slug: str, files: dict[str, str]) -> None:
    """Écrit les fichiers d'un tableau neuf et les dépose aussitôt sur S3, sans attendre le passage du watcher."""
    put(slug, files)
    for name, content in files.items():
        s3.interactive.upload(f"{slug}/{name}", content.encode())


def drop_dashboard(slug: str) -> None:
    with get_db() as session:
        session.execute(delete(Dashboard).where(Dashboard.slug == slug))
    shutil.rmtree(config.INTERACTIVE_DIR / slug, ignore_errors=True)
    # Why: le watcher a déjà poussé le dossier sur S3, d'où l'application le restaurerait au boot.
    for entry in s3.interactive.list_files(f"{slug}/"):
        s3.interactive.delete(entry["path"])


def declared(title: str) -> Iterator[str]:
    """Un TDB servi depuis S3, avec un filtre, deux onglets et une page plus haute que le panneau."""
    slug = f"e2e-tdb-{uuid.uuid4().hex[:8]}"
    create_dashboard(
        slug=slug,
        title=title,
        description="e2e",
        website=None,
        category=None,
        tags=[],
        has_cron=False,
        first_author_email="e2e@inclusion.gouv.fr",
        created_in_conversation_id=None,
    )
    # Why: un fichier du gabarit que le watcher porterait plus tard sur S3 passerait pour un changement du tableau.
    template = {f.name: f.read_text() for f in (config.INTERACTIVE_DIR / slug).iterdir() if f.is_file()}
    serve(slug, template | {"index.html": INDEX, "app.js": SCRIPT, "style.css": STYLE})
    yield slug
    drop_dashboard(slug)
