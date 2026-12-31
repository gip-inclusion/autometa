# T07 · API et lecteur

## But
Servir un TDB interne à `/tdb/<slug>/` et répondre à ses requêtes, à toute personne connectée. Le navigateur n'envoie que des filtres (D10).

## Contexte
- Contrats « API », « Lecteur » et « S3 » du README. Design D2b, D6, D7b.
- `HORS/recherche/existant.md` : sections 2.1 et 2.8, X4, X12, CH3, CH7, CH11, CH22.
- T04 fournit `engine.read` et `EngineError`, T01 `load_manifest`, T03 le contrôle du code. Le cache arrive par T06 sans rien changer ici.
- T05 avance en parallèle : son `index.html` contient `<script type="application/json" id="tdb-config">{}</script>`. Les tests de T07 écrivent leur propre page avec cette balise.
- Gardes : `tests/test_login.py` exige qu'une route nomme une seule ligne d'accès et qu'une ligne ait sa route.

## Périmètre
- `web/routes/tdb.py`, route d'API :
  - accès par la ligne existante `("read", "dashboard")` : toute personne connectée. Aucune ligne neuve ;
  - corps limité à `filters` et `version`. Champ en trop, JSON illisible ou mauvais type : 400, pas le 422 de FastAPI, réservé aux réponses trop grandes ;
  - `version` doit être la version interne en cours du slug. Version retirée ou remplacée : 409. Inconnue : 404. Cette règle vit dans une fonction à part, que T12 complète pour les brouillons et que T16 appelle ;
  - chaque `EngineError` devient `{"error", "message"}` avec son statut. Réponse en `Cache-Control: no-store`.
- `web/routes/tdb.py`, lecteur `/tdb/<slug>/` et `/tdb/<slug>/<fichier>` :
  - sert la version interne en cours, depuis S3, sous `tdb/<slug>/<sha>/`, par l'app et sans redirection ;
  - ne sert que les fichiers dont l'empreinte est dans la version signée, rendue par `load_manifest`, et seulement si elle est la bonne. Sinon 404 et `logger.error`. Les fichiers de `sql/` ne sont jamais servis, `tdb.json` l'est ;
  - remplace `{}` dans la balise `tdb-config` par slug, version et mode `live`, avec `<` échappé ;
  - `Cache-Control: no-cache` ; `/tdb/<slug>` redirige vers `/tdb/<slug>/` ;
  - `draft` et `embed` ne sont pas des slugs : 404 ici, routes de T12 et T16, montées avant celle-ci.
- `TDB_ENABLED` faux : 404 partout, après le contrôle d'accès (`tests/test_login.py` attend 401 sans connexion).
- `web/s3.py` : `tdb = S3Store("tdb/")`. `web/tdb/register.py` y dépose les fichiers de chaque version avant de la rendre interne. Dépôt en échec : l'ancienne version reste. À empreintes égales, redéposer les objets absents et recalculer les tables lues, sans changer le sha : une version enregistrée avant T03 ou T07 n'a ni les uns ni les autres. Garder l'appel à L1 posé par T03.
- `web/csp.py` : politique propre à `/tdb/<slug>/` :
  - `default-src 'none'`, `object-src 'none'`, `frame-src 'none'`, `form-action 'none'`, `base-uri 'none'`, `frame-ancestors 'self'` ;
  - `connect-src` : `<hôte>/api/tdb/<slug>/` et `<hôte>/tdb/<slug>/`, l'hôte étant celui de la requête, contrôlé par un motif strict, 400 sinon ;
  - `script-src` : `'self'`, `'unsafe-inline'`, Matomo. `style-src` : `'self'`, `'unsafe-inline'`. `font-src` : `'self'`, `data:` ;
  - `img-src` : `'self'`, `data:`, Matomo, `https://*.tile.openstreetmap.org` ;
  - rapports vers `/api/csp-report`. La politique de `/interactive/` ne change pas.
- `web/routes/query.py` : `dashboard_slug` reconnaît aussi `/tdb/<slug>/`, pour les rapports CSP.
- Limite connue, à écrire dans le rapport : la CSP n'isole pas un TDB de la page du chat, de même origine. Contrôle du code (T03) et relecture complètent (D10).
- Hors périmètre : brouillon, panneau et adresses dans les listes (T12), bascule après fusion (T13), intégré (T16).

## Vérification
```bash
make lint
make test
uv run --frozen pytest tests/test_tdb_routes.py tests/test_csp.py tests/test_login.py tests/test_access.py
uv run --frozen pytest -m integration tests/test_tdb_routes_live.py
make browsers
uv run --frozen pytest browser/test_tdb_reader.py -m browser
```
- Le dernier test demande l'app de la tâche, servie avec `TDB_ENABLED=true`, `AGENT_BACKEND=fake`, un S3 local, `E2E_BASE_URL` sur son port, et `AUTOMETA_TABLES_DATABASE_URL` sur l'entrepôt synthétique. Il crée l'entrepôt synthétique et pose un TDB à lui dans la base et le S3 de l'app : pytest et l'app partagent `TDB_REGISTRY_KEY`, la base et le S3. Il se saute si la cible n'a pas `TDB_ENABLED`, car la CI de navigateur lance tout `browser/` sans ce réglage.
- Refus prouvés : SQL dans le corps, filtre inconnu, mauvais type, sans connexion, autre slug avec un sha valide, `../`, fichier non listé, `sql/`.
- Preuve négative 1 : accepter les champs en trop, le test du SQL envoyé devient rouge ; refuser à nouveau.
- Preuve négative 2 : modifier un fichier dans S3, 404. Retirer le contrôle d'empreinte, rouge ; le remettre.
- Preuve négative 3, au navigateur : depuis la page du TDB, un appel externe, un appel à un autre TDB et un appel à `/api/query` sont bloqués. Élargir `connect-src`, rouge ; le remettre.

## Fini quand
- `/tdb/<slug>/` affiche une réponse du moteur dans un navigateur, en local.
- Les statuts 400, 401, 403, 404, 409, 422, 503 et 504 ont chacun un test.
- `tests/test_csp.py` garde ses cas actuels sans modification.
- Le rapport porte la mention « zone critique » pour `web/s3.py`.
- Repli : S3 local impossible, les tests simulent `web.s3.tdb` et la preuve au navigateur est notée manquante pour T11.
