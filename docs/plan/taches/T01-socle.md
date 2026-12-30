# T01 · Socle

## But
Poser tout ce que les autres tâches partagent : schéma du manifeste, tables, réglages, paquet `web/tdb/`, TDB inventé et entrepôt synthétique. Après T01, les autres tâches avancent en parallèle sans toucher aux mêmes fichiers.

## Contexte
- Contrats : `docs/plan/README.md`, section « Contrats communs ». T01 les écrit en code, sans les modifier.
- Inventaire : `HORS/recherche/existant.md`, sections 2.6, 2.7, 2.8, 2.13 et 2.14, constats X13 à X15, choix CH2, CH9, CH10, CH20, CH23.
- Tête Alembic au 30/12 : `695cbbcf08cb`. La relire par `uv run alembic heads` avant d'écrire la migration.

## Périmètre
- `web/tdb/__init__.py` et `web/tdb/manifest.py` : modèle pydantic de `tdb.json`, chargement d'un dossier `tdb/<slug>/`. Refus d'un champ inconnu, d'un type de filtre hors `integer`, `date`, `code`, d'une requête sans fichier SQL, d'un fichier SQL non déclaré, d'un filtre utilisé mais non déclaré, d'un TDB `embeddable` sans `scope_column`, d'une requête `notion` sans `base` ni `properties`, d'un slug `draft` ou `embed`, d'un filtre à liste par requête dont la requête a un filtre ou n'est pas déclarée.
- `web/models.py` et une seule migration : `tdb_versions` (slug, sha, manifeste en JSON, empreinte SHA-256 de chaque fichier, signature, `is_internal`, `is_published`, `draft_id` (nul hors brouillon), dates ; au plus une version interne et une publiée par slug, garanti par la base), `tdb_drafts` (slug, conversation, branche, numéro de PR, `head_sha` du dernier commit, `preview_sha` de la dernière version valide, `closed_at`, dates, au plus un brouillon ouvert par slug, garanti par la base), `tdb_queries` (slug, sha, nom, source, SQL, tables lues, lecture d'un `raw*`, signature), `tdb_runs` (slug, sha, requête, durée, lignes, en cache ou non, code d'erreur, date), colonne `dashboards.mode` (`cron` par défaut). Aucune valeur de filtre n'est stockée.
- `web/tdb/registry.py` : écrire, signer et relire une ligne de `tdb_queries` et de `tdb_versions` (HMAC-SHA256, `TDB_REGISTRY_KEY`), sur les champs listés dans le README. `load_manifest(slug, sha)` rend le manifeste et les empreintes vérifiés. Une signature absente ou fausse lève une erreur.
- `web/config.py`, `.env.example` : réglages `TDB_*` du README. `TDB_ENABLED` faux par défaut : les routes TDB répondent alors 404.
- `web/tdb/register.py` : `python -m web.tdb.register` enregistre les dossiers `tdb/*` du code déployé, avec le sha du déploiement. `postdeploy.sh` l'appelle.
  - Sha : `CONTAINER_VERSION`, posée par Scalingo, lue dans `web/config.py`. Absente : empreinte SHA-256 des fichiers du TDB, coupée à 40 caractères, notée comme écart.
  - Empreintes égales à celles de la version interne : rien n'est écrit, le sha reste l'ancien.
  - `TDB_ENABLED` faux ou `TDB_REGISTRY_KEY` vide : une ligne de journal, code 0. `postdeploy.sh` est en `set -e`, une erreur casserait le déploiement.
  - Crée la ligne `dashboards` si elle manque, par `ensure_dashboard(slug, title, author=None)` : `mode='live'`, titre du manifeste, auteur `config.DEFAULT_USER` par défaut. T13 réutilise cette fonction.
- `web/routes/tdb.py`, `tdb_drafts.py`, `tdb_bundles.py`, `tdb_embed.py` : routeurs vides, montés dans `web/app.py`. Les lignes de `web/access.py` arrivent avec leurs routes (T07, T12, T13, T16).
- `tdb/demo/` : TDB inventé, un filtre `code`, un filtre `date`, deux requêtes, `scope_column` et `export` déclarés.
- `tests/conftest.py` : tables ajoutées à la remise à zéro, `AUTOMETA_TABLES_DATABASE_URL` forcée vers la base de test, fixture `warehouse` : crée deux tables et une vue, valide (`commit`), puis les supprime.
- `tests/tdb_warehouse.py` : les mêmes tables et lignes, lancé hors pytest par `python -m tests.tdb_warehouse`. La fixture l'appelle.
- Hors périmètre : analyse du SQL (T03), exécution (T04), front (T05).

## Vérification
```bash
make lint
make test
uv run --frozen pytest tests/test_tdb_manifest.py
uv run --frozen pytest -m integration tests/test_tdb_registry.py tests/test_tdb_register.py
uv run --frozen alembic heads
make migrate && uv run --frozen alembic downgrade -1 && make migrate && make check-migrations
```
- Preuve négative 1 : modifier en base le SQL d'une requête, puis le manifeste d'une version, la relecture échoue ; retirer la vérification, le test devient rouge ; la remettre.
- Preuve négative 2 : avec une fausse URL d'entrepôt dans l'environnement, les tests visent quand même la base de test.

## Fini quand
- `uv run alembic heads` rend une seule tête, et la migration monte puis descend.
- `python -m web.tdb.register` lancé deux fois laisse une seule version de `demo` et une ligne `dashboards`. Avec un nouveau sha et les mêmes fichiers, rien ne change. Sans `TDB_ENABLED`, il sort en 0.
- Chaque refus du manifeste a un cas de test.
- Le rapport contient la mention « zone critique » pour `web/models.py` et `alembic/`.
