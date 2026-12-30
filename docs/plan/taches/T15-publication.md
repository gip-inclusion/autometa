# T15 · Publication

## But
Publier un TDB lu en direct : un export par région, déposé dans le bucket public de test. Le lecteur du lien public filtre par région sans qu'aucun appel n'arrive à l'app.

## Contexte
- `HORS/recherche/existant.md` : sections 2.5, 2.13 et 2.14, constats X10 et X17, choix CH6, CH10 et CH21. `HORS/recherche/prerequis-et-risques.md` : « CDN de staging » et essai P5.
- Design : `tdb-decisions.md`, codes T5 (O17, export), P2, D4b, Q11.
- Code repris : `web/publications.py`, `web/s3.py`, `web/routes/dashboards.py` (route `publish`, fiche du TDB), `web/templates/dashboard_detail.html`.
- Posé avant : tables (T01), moteur et cache (T04, T06), mode fichiers de `tdb.js` (T05), TDB simple (T09). Lire leurs rapports.
- L'agent du chat n'a pas `TDB_REGISTRY_KEY` : le skill `publish_dashboard` ne peut pas exporter. L'export tourne donc dans l'app.

## Périmètre
**Export, `web/tdb/export.py`**
- Pour chaque requête du manifeste et chaque valeur permise du filtre `export`, appeler le moteur, une requête à la fois, et écrire sa réponse JSON. Exporter aussi le cas sans filtre (France entière) quand il est permis. Une requête sans ce filtre donne un seul fichier.
- Chemins : ceux du contrat « Mode fichiers » du README.
- Copier les fichiers du front, sans `sql/`. Écrire slug, sha et `"mode": "files"` dans la balise `tdb-config`, sinon la page publiée affiche une erreur. Ajouter `export.json` : slug, sha, date, nombre de fichiers.
- Petits effectifs : pas de masquage, mêmes chiffres que l'interne (D21).
- Refuser, avec un code et un message français : valeur d'export hors du motif du README, pas d'`export` dans le manifeste (cas du lourd et de Notion), requête qui utilise un autre filtre que celui de l'export, une seule réponse en erreur. Un export incomplet n'est jamais mis en ligne.
- Commande de relance (CH21) : `python -m web.tdb.export refresh <publication_id>` réexporte les données avec le sha publié. Version absente du registre : erreur « version retirée, republiez ».

**Publication, `web/publications.py`**
- Pour `dashboards.mode = live` seulement ; le mode `cron` garde son comportement et ses tests.
- Adresse neuve à chaque publication : `dashboards/poc-tdb/<slug>-<id>/`. `public_url` suit. Si l'adresse finissant par `/` ne sert pas la page, donner celle qui finit par `/index.html`.
- `production` est refusé pour ce mode (D16), et son bouton masqué.
- L'export peut dépasser les 30 s du routeur : la route répond 202, le travail continue en arrière-plan, et `last_refresh_status` passe de `running` à `success` ou `failure`. La fiche du TDB affiche cet état. `running` depuis plus de 10 minutes s'affiche en échec, relançable.
- Republier : exporter la nouvelle version, puis retirer l'ancienne (fichiers et `unpublished_at`). Un échec laisse l'ancienne en ligne.
- Dépublier : effacer ses fichiers, dater la ligne. Tout effacement hors de `dashboards/poc-tdb/<slug>-<id>/` est refusé.
- `refresh` du mode `cron` ne traite pas une publication `live` : il viderait son dossier public. « En retard » compare le sha interne au sha de `export.json`.
- Publier met `tdb_versions.is_published` à vrai sur ce sha, republier le déplace, dépublier le retire. Un sha qui n'est plus ni interne ni publié est nettoyé par la fonction de T13. Test : publier, mettre en ligne une nouvelle version, `refresh` marche encore.

**S3, `web/s3.py`** : `put_object` accepte `Cache-Control` et la compression gzip, sans changer le défaut. Fichiers publiés : `max-age=60` (CH6).

**Skill** : pour un TDB `live`, `publish_dashboard` renvoie vers le bouton de la fiche du TDB.

- Décisions : D14, D16, D19. Hors périmètre : relance automatique, vidage du CDN, bucket de prod (hors POC) ; mesures sur l'app de test (T19) ; SQL et front du simple (T09) ; consignes de l'agent (T14).
- Repli : si `tdb.js` n'a pas de mode fichiers, l'ajouter dans le gabarit, le recopier dans les `tdb/*` existants, noter l'écart.

## Vérification
```bash
make lint && make test
uv run --frozen pytest -m "integration or not integration" tests/test_tdb_export.py tests/test_publications.py tests/test_publication_refresh.py tests/test_publication_drift.py tests/test_s3.py tests/test_s3_publications.py
uv run --frozen pytest -m browser browser/test_tdb_published.py
```
- `tests/test_tdb_export.py` dérive de `tdb/demo` un TDB dont les requêtes n'utilisent que le filtre d'export. Cas : chaque valeur a son fichier, les refus, P2 (une colonne retirée de l'interne, fichiers publiés identiques octet pour octet), dépublier puis republier.
- `browser/test_tdb_published.py` sert le dossier exporté par un simple serveur de fichiers, sans app : chaque région s'affiche, et la liste des requêtes du navigateur ne contient ni `/api/` ni l'adresse de l'app.
- Preuves négatives, une par une, test rouge puis garde remise : préfixe d'effacement, exclusion du mode `live` dans `refresh` (le dossier public doit rester plein), refus de `production`.

## Fini quand
- Un TDB dérivé de `demo` est publié, republié et dépublié en local (RustFS de `docker-compose.yml`), avec la liste des objets S3 à chaque étape dans le rapport.
- `tests/test_publications.py` passe sans assertion retirée.
- Le rapport écrit que le vidage du CDN n'est pas démontrable sur staging, qui ne garde rien en cache.
- Le rapport contient la mention « zone critique » pour `web/s3.py`.
