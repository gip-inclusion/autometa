# T16 · TDB intégré

## But
Afficher un TDB dans la page d'une autre application, avec un jeton signé qui limite les données à un périmètre. Preuve par une page de test : aucune équipe partenaire n'est sollicitée (D15).

## Contexte
- `HORS/recherche/existant.md` : sections 2.1 (CSP, `/static`), 2.8 et 2.13, constat X9, choix CH22 et CH23.
- Design : `tdb-decisions.md`, codes T6 (jeton), V3 (périmètre imposé par le moteur), D4b (page ouverte sur une version retirée), D7c.
- Posé avant : `web/routes/tdb_embed.py` vide et `embeddable`, `scope_column` (T01), moteur et son enveloppe (T04), API, lecteur et CSP (T07). `joserfc` est installé.
- Modèle d'un petit serveur de test : `tests/oidc_provider.py`.

## Périmètre
**Jeton, `web/tdb/embed.py`**
- JWT HS256, algorithme imposé. Contenu : application (`iss`), slug du TDB, liste des valeurs du périmètre, `iat`, `exp`. Durée de vie de 60 minutes au plus.
- `TDB_EMBED_KEYS` : JSON `{"<app>": {"key": "...", "tdb": ["<slug>"], "origins": ["https://..."]}}`, sur une ligne et sans espace. Une origine `http://127.0.0.1:<port>` est admise. Une clé par application, limitée à ses TDB. JSON illisible : l'app démarre, aucun intégré n'est servi, et l'erreur est journalisée sans la valeur.
- Refus en 403, un code par cas : signature fausse, jeton expiré, durée trop longue, application inconnue, TDB non permis à cette application, périmètre absent, périmètre vide, TDB non `embeddable`.
- Le jeton n'apparaît dans aucun journal ni message d'erreur.

**Routes, `web/routes/tdb_embed.py`**
- `GET /tdb/embed/<slug>/` et ses fichiers de front : ouverts à tous, sans aucune donnée. Seuls les TDB `embeddable` répondent, les autres donnent 404. Rien n'est chargé depuis `/static` ni `/common`, qui exigent une session.
- `POST /api/tdb/embed/<slug>/q/<requête>` : même corps et même réponse que l'API du README, jeton dans `Authorization: Bearer`. Cette route ignore tout cookie de session. L'API interne n'accepte pas de jeton.
- `web/origin.py` refuse en 403 un POST avec `Authorization` sans `Origin` ni `Sec-Fetch-Site` : un script de test envoie `Origin: <adresse de l'app>` et vérifie le code d'erreur du corps, pas le seul statut.
- Une version retirée, jugée par la fonction de T07, répond 409, et la page affiche « nouvelle version, recharger ».
- Lignes ajoutées dans `web/access.py`, et dans la liste `PUBLIC` de `tests/test_login.py`.

**Périmètre**
- Ne pas modifier `engine.py` ni `cache.py` : l'enveloppe (T04) et la clé de cache (T06) prennent déjà `scope`. Passer la liste du jeton dans `scope`.
- `embed.py` refuse en 403, avant `engine.read`, une valeur absente du jeton pour le filtre du même nom que `scope_column`. Le navigateur ne peut donc ni changer ni élargir le périmètre.

**TDB d'essai, `tdb/essai-s3/`** (D22)
- Le simple n'est pas `embeddable` et `demo` n'existe pas dans l'entrepôt : ce petit TDB permet la preuve sur de vraies données.
- Une requête `organisations` sur `public.organisations`, agrégée par région : colonnes `region`, `total` (nombre d'organisations) et `types` (nombre de types). Filtre `region` de type `code`, valeurs par la requête `regions`.
- Code de région : `regexp_replace(lower(coalesce("région", 'Non renseignée')), '[^a-z0-9]+', '-', 'g')`, le même dans les deux requêtes, conforme au motif d'export. `regions` rend `value`, `label` (le nom) et `region`.
- `scope_column` et `export` sur `region`, `embeddable` vrai. Front du gabarit, un tableau et un graphique. Test sur l'entrepôt synthétique, avec une table `organisations` inventée.

**Front et CSP**
- `tdb.js` du gabarit : le mode reste `live`, l'intégré se reconnaît au préfixe `/tdb/embed/`. Dans ce cas, appeler `/api/tdb/embed/`, lire le jeton dans le fragment `#`, le retirer de l'adresse, le garder en mémoire seulement, l'envoyer en en-tête (CH22). Recopier ce fichier dans les `tdb/*` existants.
- `web/csp.py` : `frame-ancestors` limité aux origines des applications admises sur ce TDB, `connect-src` limité à `/api/tdb/embed/<slug>/` et `/tdb/embed/<slug>/`. T12 touche aussi ce fichier. Les routes internes gardent leur règle.

**Page de test, `tests/embed_host.py`**
- Serveur local sur sa propre origine, port 8765 par défaut. Options : adresse de l'app, slug, application, périmètre, durée de vie, et cas `sans-perimetre`. La clé est lue dans l'environnement, jamais affichée. La page contient un cadre avec le jeton dans le fragment.

- Décisions : D15, D22. Hors périmètre : intégration dans une vraie application, renouvellement automatique du jeton, plusieurs clés par application (hors POC) ; mesures sur l'app de test (T19).
- Repli : si le navigateur bloque le cadre pour une raison étrangère au code, prouver l'isolation par des appels HTTP, garder l'erreur de console dans le rapport, noter le parcours de navigateur comme non prouvé.

## Vérification
Démarrer l'app avec `TDB_ENABLED` et une `TDB_EMBED_KEYS` créée à l'exécution, puis la page de test sur un autre port.
```bash
make lint && make test
uv run --frozen pytest -m "integration or not integration" tests/test_tdb_embed.py tests/test_login.py tests/test_csp.py tests/test_origin.py
E2E_BASE_URL=http://127.0.0.1:<port> uv run --frozen pytest -m browser browser/test_tdb_embed.py
uv run --frozen python -m lib.tdb_sql tdb/essai-s3
```
- Deux périmètres de `tdb/demo` : sorties non vides et sans ligne commune, sur chaque requête.
- Même requête avec le périmètre A puis B, cache actif : B ne reçoit pas la réponse de A.
- Chaque refus listé plus haut a son cas, dont le jeton expiré et le jeton sans périmètre.
- `browser/test_tdb_embed.py` se saute si la cible n'a pas `TDB_ENABLED`.
- Le navigateur affiche le TDB depuis la page de test, et refuse le cadre depuis une origine non déclarée.
- Preuves négatives, une par une, test rouge puis garde remise : enveloppe du périmètre, périmètre dans la clé du cache, valeur de filtre hors du jeton, contrôle de `exp`, refus du périmètre vide, `frame-ancestors`.

## Fini quand
- Les six preuves négatives sont dans le rapport, avec la fin de chaque sortie rouge.
- Une recherche du jeton de test dans les journaux du serveur local ne trouve rien.
- `tests/embed_host.py --help` décrit les options, et le rapport donne la commande que T19 lancera contre l'app de test.
- Le rapport contient la mention « zone critique » pour `web/access.py`.
