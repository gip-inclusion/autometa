# T03 · Contrôle du SQL (L1)

## But
Refuser tout SQL dangereux avant qu'il s'exécute, avec un message que l'agent sait corriger seul. Le même contrôle tourne dans la CI, dans l'app et dans un skill (D17).

## Contexte
- `HORS/recherche/existant.md` : X5, X13, X14, CH3, CH4, CH7, CH13, CH23, fin de la section 2.7 (paramètres).
- Design D12, V1 et V3 dans `tdb-decisions.md`. Aucune liste de schémas ni de tables : les droits du compte font foi.
- T01 fournit `web/tdb/manifest.py`, `web/tdb/register.py`, `tdb/demo/`.
- La licence de `pglast` pour l'app est acceptée (D17).

## Périmètre
- `pyproject.toml`, `uv.lock` : `pglast` en dépendance normale, pas dans le groupe `dev`.
- `lib/tdb_sql.py` : `check(dossier)` rend la liste des erreurs, chacune avec un code, le fichier, la ligne si elle est connue, et une phrase française qui dit quoi changer. Commande : `python -m lib.tdb_sql tdb/<slug>`, code 1 s'il y a une erreur. T14 l'appelle depuis un skill.
- Le SQL passe par `sqlalchemy.text` compilé en `numeric_dollar`, puis par l'analyseur. Sont refusés :
  - un SQL illisible, un `;` final, plusieurs instructions, autre chose qu'un `SELECT` ;
  - une écriture dans un `WITH`, `SELECT INTO`, `FOR UPDATE` et ses variantes ;
  - toute fonction hors liste fermée, ou préfixée par un autre schéma que `pg_catalog` ;
  - `XMLTABLE`, `JSON_TABLE`, `current_date`, `now()`, `current_user` et les autres valeurs de session (utiliser `:today`) ;
  - un paramètre non déclaré dans les filtres de la requête, un filtre déclaré mais inutilisé, un paramètre sans `cast(:nom as type)`, un type différent du filtre (`integer` : `integer` ou `bigint` ; `date` et `:today` : `date` ; `code` : `text`) ;
  - pour un TDB `embeddable`, une requête dont la sortie n'a pas `scope_column`, ou qui sort `*`.
- Fonctions admises :
  - agrégats : `count`, `sum`, `avg`, `min`, `max`, `array_agg`, `string_agg`, `bool_and`, `bool_or`, `percentile_cont` ;
  - fenêtres : `row_number`, `rank`, `dense_rank`, `lag`, `lead`, `first_value`, `last_value` ;
  - nombres : `abs`, `round`, `ceil`, `floor` ;
  - texte : `lower`, `upper`, `btrim`, `ltrim`, `rtrim`, `substring`, `left`, `right`, `length`, `replace`, `split_part`, `concat`, `concat_ws`, `lpad`, `regexp_replace`, `to_char` ;
  - dates : `date_trunc`, `date_part`, `extract`, `make_date`, `to_date` ;
  - listes : `unnest`, `generate_series`.
- `coalesce`, `nullif`, `greatest`, `least` et `case` sont admis : l'analyseur ne les voit pas comme des fonctions.
- Une fonction légitime manquante s'ajoute par T09, T10 ou T17, avec un cas de test, jamais si elle exécute du SQL, lit un fichier ou écrit.
- `tables(sql)` : tables et vues lues, noms de CTE exclus, et vrai si l'une est dans un schéma `raw*`.
- `lib/tdb_front.py`, appelé par la même commande : dans `index.html`, `app.js` et les autres `.js`, `vendor/` exclu, refuse `parent`, `top`, `opener` et `frameElement` pris sur la fenêtre (ou nus, hors propriété d'un objet comme `rect.top`), `/api/` hors de `tdb.js`, et toute ressource externe sauf `https://matomo.inclusion.gouv.fr` et les tuiles `https://*.tile.openstreetmap.org`. Dans `tdb.js`, seul `/api/tdb/` est admis. Ne comptent ni les clés d'objet (`top:`), ni les chaînes, ni les commentaires. Ressource externe : `src` ou `href` de `script`, `link`, `img` et `iframe`, `url()`, `import`, `fetch`. Les liens `<a>` et les espaces de noms SVG sont admis. Dans `vendor/`, seules les ressources externes chargées par `url()` ou `import` sont refusées. Ce filtre lit du texte : un code qui se cache lui échappe, limite acceptée (D10).
- `web/tdb/register.py` : un TDB refusé n'est pas enregistré, l'erreur est journalisée, les autres continuent et le déploiement n'échoue pas. Pour un TDB accepté, les tables et la marque `raw*` vont dans `tdb_queries`. Chaque vue est gardée et complétée par ses tables, lues dans le catalogue PostgreSQL en lecture seule (CH13), par `lib.query` et non par `engine.py`, par une fonction que T13 réutilise.
- Repli : entrepôt injoignable à l'enregistrement, garder les noms donnés par l'analyseur et journaliser. T06 ne met pas en cache une table sans version.
- Une requête de source `notion` n'a pas de SQL : contrôle fait par T17. Hors périmètre : exécution (T04), workflow de CI (T13), skill (T14).

## Vérification
```bash
make lint
make test
uv run --frozen pytest tests/test_tdb_sql.py tests/test_tdb_front.py
uv run --frozen pytest -m integration tests/test_tdb_register_control.py
uv run --frozen python -m lib.tdb_sql tdb/demo
```
- `tests/test_tdb_sql.py` : un cas par refus, dont `query_to_xml`, `pg_read_file`, `with d as (delete …) select`, deux instructions ; au moins 10 requêtes légitimes acceptées, avec jointure, fenêtre, CTE, accents et `'10:30'`. Un test contrôle chaque dossier de `tdb/*` : la CI l'exécute déjà.
- Preuve négative 1 : retirer le contrôle des fonctions, le cas `query_to_xml` devient rouge ; le remettre.
- Preuve négative 2 : retirer l'appel dans `register.py`, un TDB interdit s'enregistre et le test devient rouge ; le remettre.
- Preuve négative 3 : retirer le contrôle de `parent`, le cas `parent.fetch('/api/query')` devient rouge ; le remettre. Un test passe le front de `docs/dashboard-template/`, `browser/fixtures/chart.umd.js` compris : aucun faux refus sur `top` ou `parent`.

## Fini quand
- 100 % des requêtes interdites sont refusées, aucune légitime ne l'est.
- `python -m lib.tdb_sql tdb/demo` sort en 0, et en 1 sur une copie de `demo` qui écrit.
- Une vue de l'entrepôt synthétique est enregistrée avec ses tables.
- Le rapport donne la taille ajoutée par `pglast`.
