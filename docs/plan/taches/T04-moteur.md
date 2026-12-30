# T04 · Moteur de lecture

## But
Exécuter une requête déclarée sur l'entrepôt, en lecture seule, avec des filtres vérifiés et des limites fixes. L'API (T07), le cache (T06), l'intégré (T16) et l'export (T15) passent tous par lui.

## Contexte
- `HORS/recherche/existant.md` : section 2.7, X13, X14, CH2, CH10, CH17 à CH20, CH23, CH25, et le piège `check_python.py` de la section 2.13.
- T01 fournit `manifest.py`, `registry.py` (ligne signée), les tables et l'entrepôt synthétique.
- Ne pas passer par `lib/pg.py`, qui ouvre une connexion par requête. Reprendre `_run_traced_query` de `lib/query.py` comme modèle de trace.

## Périmètre
- Filtres et colonne de périmètre d'une version : lus par `load_manifest(slug, sha)` de `web/tdb/registry.py` (T01), jamais dans un fichier.
- `web/tdb/engine.py` : `async def read(slug, version, query, filters, scope=None) -> dict`, entrée des routes. Elle rend `columns`, `rows`, `read_at`, `cached` (toujours faux ici). `EngineError` porte le statut, le code et le message du contrat d'API.
- Même fichier : `async def execute(sql, manifest, query, filters, scope=None) -> dict`, sous `read`, sans registre, cache ni `tdb_runs`. Mêmes filtres, enveloppe, lecture seule et limites. Pour les scripts de comparaison (T09, T10), les skills (T14) et les constats. Jamais appelée par une route.
- SQL : lu dans `tdb_queries` seulement, signature vérifiée à chaque lecture. Signature fausse : 403 et `logger.error`. Requête ou sha inconnu : 404. `read` ne juge pas si la version est encore servie : un brouillon n'est ni interne ni publié. Le 409 est rendu par la fonction de T07.
- Filtres : un nom non déclaré pour la requête est refusé en 400. `integer` et `date` sont convertis, `code` doit être dans la liste du manifeste ou dans la colonne `value` de la requête déclarée comme liste. Celle-ci suit le même chemin : même `scope`, même budget de temps, sa ligne `tdb_runs`. Un filtre absent ou `null` est lié à `NULL` : le SQL décide que cela veut dire « tous ».
- `:today` : date du jour dans `config.DISPLAY_TIMEZONE`, liée par le moteur. Une valeur envoyée sous ce nom est refusée.
- Enveloppe : toute requête s'exécute comme sous-requête, construite par SQLAlchemy sans f-string, avec un plafond de 5 001 lignes.
- `scope` est une liste de valeurs : l'enveloppe filtre sur `scope_column`, comparée en texte. Liste vide, TDB non `embeddable` ou colonne absente en sortie : 403.
- Pool dédié : 3 connexions par processus, sans dépassement, ouvert à la première lecture, `default_transaction_read_only=on`, transaction `READ ONLY` courte. Exécuteur de 3 threads propre au moteur, jamais celui du chat. Aucune session de la base de l'app n'est tenue pendant la requête.
- Temps : 28 s au plus de bout en bout. Attente d'une place (sémaphore asyncio de 3) : 10 s au plus, puis 503 « réessayer ». Exécution : 25 s ou ce qui reste des 28 s, puis 504.
- Autre erreur de l'entrepôt : 503 avec le code `warehouse_error`, message français sans texte SQL.
- Réponse au-delà de 5 000 lignes ou 1 Mo de JSON : 422, jamais de coupe silencieuse. Décimaux rendus en nombres, dates en ISO.
- `tdb_runs` : une ligne par lecture, succès ou erreur. Au démarrage du pool, effacer celles de plus de 30 jours (CH20). Aucune valeur de filtre dans `tdb_runs`, les journaux ou les traces.
- Une source `notion` rend 404 jusqu'à T17.
- Hors périmètre : cache et exécution unique (T06, qui s'insère dans `read`), route et droits (T07), jeton d'intégré (T16).

## Vérification
```bash
make lint
make test
uv run --frozen pytest tests/test_tdb_engine.py
uv run --frozen pytest -m integration tests/test_tdb_engine_warehouse.py
```
- Unit : filtres refusés (inconnu, mauvais type, hors liste, `today`), conversions. Integration : le reste, sur `tdb/demo`.
- Preuve négative 1, écriture : une ligne signée dont le SQL appelle une fonction de test qui insère. L'entrepôt refuse. Retirer les deux gardes (`default_transaction_read_only` et `READ ONLY`), le test devient rouge ; les remettre.
- Preuve négative 2, signature : modifier le SQL en base, 403. Retirer la vérification, rouge ; la remettre.
- Preuve négative 3, périmètre : deux `scope` donnent des lignes disjointes. Retirer le filtre de l'enveloppe, rouge ; le remettre.
- Requête trop longue, limite abaissée dans le test : coupée, 504, connexion rendue au pool.
- Attente abaissée dans le test, trois lectures plus longues qu'elle en cours : la quatrième reçoit 503, et `run_in_thread` répond toujours en moins d'une seconde.

## Fini quand
- `read("demo", …)` rend les valeurs attendues pour les deux requêtes du TDB inventé.
- Chaque statut listé plus haut a un test.
- `execute` rend les mêmes lignes que `read` sur `demo`, et n'écrit rien en base. Un test vérifie qu'aucun module de `web/routes/` ne l'importe.
- Un test vérifie que la valeur d'un filtre n'apparaît ni dans `caplog` ni dans `tdb_runs`.
