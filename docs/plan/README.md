# Chantier POC TDB

But et test final : `decisions.md`. Périmètre et preuves attendues : `docs/plans/tdb-poc.md`, section 6. Tâches : `dag.json`.

## Sources hors git

Dossier `HORS` = `/Users/cdarnis/orca/workspaces/autometa/cdarnispro-feat-poc-tdb/data/tdb-poc/`, en lecture seule.

| Chemin | Contenu |
|---|---|
| `HORS/recherche/existant.md` | Inventaire du code (fichier:ligne), lots, choix CH1 à CH25. **À lire par chaque fille, au moins les sections de son lot** |
| `HORS/recherche/prerequis-et-risques.md` | Accès, app de test, essais P1 à P7, limites Scalingo |
| `HORS/{simple,lourd,notion}/` | Code et données actuels des TDB de test. `lourd/data/` contient des données personnelles |
| `HORS/s0/` | Script de S0 et ses résultats |
| `/Users/cdarnis/pro/autometa/docs/plans/tdb-design.md`, `tdb-decisions.md` | Design et codes D, V, T, F |
| `~/.config/autometa-poc/` | Secrets et session de connexion : utilisés par commande, jamais affichés |

Attention aux codes : `D1` à `D20` de `decisions.md` priment. Les codes D du design s'écrivent « design D5 » dans les fiches.

## Contrats communs

Posés par T01, utilisés par toutes les tâches. Une fille ne les change pas : un manque se note comme écart.

| Contrat | Contenu |
|---|---|
| Dossier d'un TDB | `tdb/<slug>/` : `tdb.json`, `sql/<requête>.sql`, `index.html`, `app.js`, `style.css`, `components.js`, `tdb.js` (client commun, copié du gabarit), `vendor/` (bibliothèques et images copiées). Slugs interdits : `draft`, `embed` |
| Configuration de la page | Balise `<script type="application/json" id="tdb-config">{}</script>` : le serveur y écrit slug, version et mode (`live` ou `files`) |
| Mode fichiers | `data/<requête>.json` sans filtre d'export, `data/<requête>/<valeur>.json` avec, `data/<requête>/_all.json` sans valeur choisie |
| Manifeste | `tdb.json`, validé par pydantic dans `web/tdb/manifest.py` : `slug`, `title`, `filters` (nom, type `integer`, `date` ou `code`, valeurs par liste ou par requête), `queries` (nom, source `warehouse` ou `notion`, filtres utilisés), `embeddable`, `scope_column`, `export` (filtre d'export du publié). Une requête `notion` a en plus `base` (alias) et `properties` |
| Requête de liste | Donne les valeurs d'un filtre `code`. Aucun filtre, colonne `value` (texte), colonne `label` facultative. Dans un TDB `embeddable`, elle rend aussi `scope_column`. Les valeurs d'un filtre d'`export` suivent `[A-Za-z0-9_-]+`, car elles nomment des fichiers |
| Paramètres SQL | `:nom`, liés, typés. Transtypage par `cast(:nom as type)`. `:today` fourni par le moteur : `current_date` et `now()` sont refusés par L1 |
| Paquet | `web/tdb/` : `manifest.py`, `engine.py`, `cache.py`, `registry.py`, `repository.py`, `notion_source.py`, `embed.py`, `export.py`, `register.py` (T01), `drafts.py` (T12), `release.py` (T13). Contrôles partagés avec les skills : `lib/tdb_sql.py`, `lib/tdb_front.py` (T03) |
| API | `POST /api/tdb/<slug>/q/<requête>`, corps `{"filters": {...}, "version": "<sha>"}`. Réponse `{"columns": [...], "rows": [[...]], "read_at": "<ISO>", "cached": bool}`. Erreur `{"error": "<code>", "message": "<texte français>"}` avec 400 (filtre), 403, 404, 409 (version retirée), 422 (réponse trop grande), 503 (entrepôt occupé, ou `warehouse_error`), 504 (trop long) |
| Autres routes | `POST /api/tdb/embed/<slug>/q/<requête>` (jeton signé, session ignorée), `POST /api/tdb/bundle-pret` (signature dans `X-TDB-Signature`) |
| Moteur | `engine.read(slug, version, query, filters, scope=None)` : entrée des routes, sur le registre signé. `engine.execute(sql, manifest, query, filters, scope=None)` : mêmes filtres, enveloppe, lecture seule et limites, sans registre, cache ni `tdb_runs`. Réservée aux scripts et aux skills, jamais appelée par une route |
| Version servie | Une seule fonction, posée par T07, dit si un sha est encore servi (409 sinon). `engine.read` n'en juge pas : sha inconnu, 404 |
| Demandes de l'agent | Fichier `tdb-request.json` dans son dossier de travail : `{"id": "<aléatoire>", "action": "open"|"save"|"propose"|"close", "slug": "…", "title": "…"}`, `title` pour `open` seulement. Réponse dans `tdb-reply.json` : `{"id": "<le même>", "ok": bool, "version": "<sha>"|null, "url": "…"|null, "errors": ["…"]}` |
| Lecteur | `/tdb/<slug>/` (interne), `/tdb/draft/<conversation>/<slug>/` (brouillon), `/tdb/embed/<slug>/` (intégré) |
| Tables | `tdb_versions` (manifeste et empreinte des fichiers compris ; `is_internal` et `is_published`, vrais ensemble si le même sha sert aux deux ; `draft_id` pour une version de brouillon ; retirée si ni interne, ni publiée, ni version d'un brouillon ouvert), `tdb_drafts`, `tdb_queries`, `tdb_runs`, et la colonne `dashboards.mode` (`cron` ou `live`) |
| Registre | Chaque ligne de `tdb_queries` est signée (HMAC, `TDB_REGISTRY_KEY`) sur slug, sha, nom, source, SQL et tables lues. Chaque ligne de `tdb_versions` l'est sur slug, sha, manifeste et empreintes. Le moteur refuse une signature fausse |
| Réglages | `TDB_ENABLED`, `TDB_REGISTRY_KEY`, `TDB_BUNDLE_SECRET`, `TDB_EMBED_KEYS`, `TDB_GITHUB_TOKEN`, `TDB_BASE_BRANCH` (`poc/tdb`), `TDB_GITHUB_API_URL` (faux GitHub, ignoré sur serveur, garde posée par T08), `TDB_NOTION_BASES` (JSON alias vers identifiant), lus dans `web/config.py`, absents de l'environnement de l'agent |
| Limites | Requête 25 s, réponse 5 000 lignes et 1 Mo, 3 connexions à l'entrepôt par processus |
| TDB inventé | `tdb/demo/` et un entrepôt synthétique dans la base de test : seule source pour les tests automatiques. Hors pytest : `python -m tests.tdb_warehouse` crée l'entrepôt |
| Intégré d'essai | Application `essai`, page hôte sur `http://127.0.0.1:8765`, TDB `essai-s3` (T16). Alias Notion : `pipe` et `relances` |
| S3 | Préfixe `tdb/<slug>/<sha>/` dans le bucket de l'app, `dashboards/poc-tdb/` dans le bucket public de test. Aucun effacement hors de ces préfixes |

## Pour toute fiche

- **Base de test** : un worktree n'a pas de `.env`. Avant toute commande `integration`, `e2e` ou `browser` :
  ```bash
  docker build -f Dockerfile.db -t autometa-tdb-db .
  docker run -d --name tdb-txx-db -e POSTGRES_PASSWORD=test -e POSTGRES_DB=autometa_test -p <port>:5432 autometa-tdb-db
  docker run -d --name tdb-txx-redis -p <port>:6379 redis:7
  export DATABASE_URL=postgresql://postgres:test@127.0.0.1:<port>/autometa_test REDIS_URL=redis://127.0.0.1:<port>/0
  make migrate
  ```
- Les commandes Python prennent `uv run --frozen`. Un parcours de navigateur contre une app locale prend `E2E_BASE_URL=http://127.0.0.1:<port>`.
- L'app locale se lance en arrière-plan avec `WEB_PORT`, `DATABASE_URL`, `REDIS_URL`, `TDB_ENABLED=true`, `TDB_REGISTRY_KEY`, `AUTOMETA_TABLES_DATABASE_URL` sur l'entrepôt synthétique, `AGENT_BACKEND=fake` et un S3 local (RustFS de `docker-compose.yml`). pytest partage ces valeurs. L'arrêter à la fin.
- Avant de finir, fusionner `poc/tdb` dans sa branche et garder les deux côtés d'un conflit.
- Les constats vont dans `docs/plan/constats/`.
- Une fille ne touche ni aux variables de l'app ni à `poc/tdb` : elle écrit `DEMANDE ORCHESTRATRICE : <geste>` en dernière ligne à l'écran (voir `protocole.md`).
- Les tests suivent `.claude/rules/tests.md`. Toute règle de sécurité a une preuve négative : retirer la garde, montrer le test rouge, la remettre.
- Un seuil non tenu n'arrête pas le chantier : il s'écrit dans le constat avec sa mesure, et la suite continue.
- App de test indisponible : faire la preuve en local avec le TDB inventé, noter la preuve réelle manquante.

## Avant de lancer

`taches/T00-prealable.md` : ce que Clément fait lui-même. Il n'est pas dans le DAG.
