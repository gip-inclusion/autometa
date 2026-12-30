# T13 · PR, CI et mise en ligne

## But
Un brouillon devient une PR, et sa fusion met la nouvelle version interne en ligne sans autre geste. Rien d'ancien ne reste servi.

## Contexte
- `HORS/recherche/existant.md`, sections 2.6, 2.8, 2.10, 2.12 et 2.13, constats X6, X8, X9, choix CH5, CH11 à CH13. `HORS/recherche/prerequis-et-risques.md`, section 7.
- GitHub : `web/tdb/repository.py` (T08). Registre et `register.py` : T01, T07. L1 et tables lues : T03. Lire leurs rapports.
- La préparation (T00) lève l'interdit sur `.github/**` et crée l'environnement GitHub `tdb-poc` avec `TDB_BUNDLE_SECRET`.
- T12 avance en parallèle : ne pas toucher `web/runner.py`, le panneau ni `web/routes/tdb_drafts.py`.

## Périmètre
- `web/tdb/release.py` :
  - `propose` : ouvre la PR du brouillon vers `TDB_BASE_BRANCH`, avec le jeton de l'app. Une seule PR par TDB : un second appel rend la PR existante ; une autre conversation reçoit un refus avec le lien. Refus si le diff sort de `tdb/<slug>/`.
  - `close` : ferme la PR s'il y en a une, libère le slug, supprime la branche et les fichiers du brouillon.
  - `go_live` : vérifie sur GitHub que le sha est sur `TDB_BASE_BRANCH`, relit `tdb/<slug>/` à ce sha, valide le manifeste, repasse L1, déduit les tables lues (vues comprises, par le catalogue), dépose dans S3, enregistre les requêtes signées, puis bascule la version interne en une transaction. La ligne `dashboards` est créée ou mise à jour par `ensure_dashboard` (T01), en mode `live`, titre du manifeste, auteur : propriétaire de la conversation du brouillon.
  - Nettoyage après la bascule : fichiers et requêtes de l'ancien sha retirés, sauf s'il est publié. Appel avec l'ancien sha : 409. Le brouillon fusionné est clos.
- `register.py` (T01) suit les mêmes règles : il ne change rien à empreintes égales, refuse un sha plus ancien (`is_ancestor`) et fait le même nettoyage. Un sha de repli, qui n'est pas un commit, échappe au contrôle d'ancienneté : le noter. Un test par cas.
- Un sha plus ancien que la version interne est refusé. Le même sha rejoué ne change rien. Une étape qui échoue laisse l'ancienne version en ligne.
- `web/routes/tdb_bundles.py` : `POST /api/tdb/bundle-pret`, corps `{slug, sha}`, signature HMAC-SHA256 du corps dans `X-TDB-Signature`. Pas d'en-tête `Authorization` (X9). Ligne d'accès ouverte à tous et ajout à `PUBLIC` dans `tests/test_login.py`.
- Dans le même fichier, routes `POST /api/conversations/<conv_id>/tdb/<slug>/propose` et `/close`, règle `("write", "conversation")`.
- `.github/workflows/tdb.yml` : `push` sur `poc/tdb`, chemins `tdb/**`, environnement `tdb-poc`. Un appel signé par TDB changé qui a encore un `tdb.json`. L'adresse de l'app vient du numéro de la PR `poc/tdb` vers `main`. 5 essais sur 10 minutes, puis échec visible. Aucune clé S3.
- `.github/workflows/ci.yml`, job `review-app` : comparer le dernier sha déployé (déploiements GitHub `review-app-pr-<N>`) au sha poussé, par l'API `compare`, en ligne dans le YAML : ce job extrait la base de la PR (`main`), un script de `poc/tdb` y serait absent. Si seul `tdb/` a changé, ne pas déployer. Sha introuvable ou liste incomplète : déployer.
- `.github/**` encore interdit : écrire les deux fichiers dans `docs/plan/a-poser/`, noter « À faire par Clément », continuer.
- Jeton GitHub absent : `propose` et `close` répondent 503 avec un message clair. `go_live` lit le dépôt public sans jeton. Tout se prouve avec le faux GitHub de T08.
- Pendant le chantier, l'orchestratrice fusionne les PR de TDB de test, CI verte (D6). Suppression d'un TDB : hors POC.
- Décisions : D6, D10, D11. Hors périmètre : publié et republication (T15), skill (T14), fusion réelle et mesures (T18).

## Vérification
```bash
make lint && make test
uv run --frozen pytest -m integration tests/test_tdb_release.py tests/test_tdb_bundles.py
uv run --frozen pytest tests/test_login.py tests/test_required_checks.py tests/test_tdb_workflow.py
docker run --rm -v "$PWD:/repo" -w /repo rhysd/actionlint:latest .github/workflows/tdb.yml .github/workflows/ci.yml
```
- `tests/test_tdb_workflow.py` lit les deux workflows et joue leur script de tri : `tdb/` seul, `tdb/` et `web/`, dossier supprimé.
- Deux mises en ligne de suite : une seule version interne, registre et S3 sans reste de la première.
- Preuves négatives, garde retirée puis remise : signature fausse ou absente (403), sha hors de `poc/tdb`, sha plus ancien, SQL refusé par L1, PR qui touche `web/`, seconde conversation sur le même TDB.
- Échec simulé de S3 pendant la bascule : l'ancienne version répond encore.

## Fini quand
- Le cycle proposer, fusionner, mettre en ligne passe en local avec le faux GitHub.
- Ni le secret ni le jeton n'apparaissent dans un journal (test sur les logs).
- Le rapport donne à T18 les commandes du parcours réel, et porte la mention « zone critique » pour `web/access.py`.
