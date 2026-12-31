# T08 · Écriture GitHub

## But
Donner à l'app de quoi écrire un TDB sur GitHub : branche, commit, PR, relecture d'une version. T12 (brouillon) et T13 (mise en ligne) s'en servent. Le jeton ne sort jamais de ce module (D7, D16).

## Contexte
- `HORS/recherche/existant.md` : section 2.10, X16, CH11, CH12, CH16. `HORS/recherche/prerequis-et-risques.md` : section 4.
- `lib/github.py` reste la lecture, avec `GITHUB_TOKEN`. Son `request` réessaie sans jeton sur 401 : ne pas le réutiliser pour écrire.
- Le dépôt est public : branches, commits et PR sont lisibles par tous.
- Le jeton n'est pas encore posé, et aucune fille ne le reçoit. Tout se prouve contre un faux GitHub.

## Périmètre
- `web/tdb/repository.py`, par l'API Git Data avec `httpx`. Aucun dépôt cloné, aucun jeton sur disque, `timeout` explicite, aucune redirection suivie.
- Dépôt fixé dans le code : `gip-inclusion/autometa`. Base : `config.TDB_BASE_BRANCH`.
- Fonctions :
  - `create_branch(slug)` : part de la tête de la base, nom `tdb/<slug>-<8 caractères hexadécimaux au hasard>` ;
  - `commit(branch, slug, files, message)` : `files` associe un chemin relatif au TDB à un contenu en octets (envoyé en base64), ou à `None` pour l'effacer. Rend le sha ;
  - `restore(branch, slug, sha)` : nouveau commit qui reprend l'état du dossier à ce sha. Aucun historique réécrit (CH16) ;
  - `open_pull(branch, title, body)`, `pull(number)`, `close_pull(number)`, `delete_branch(branch)` ;
  - `pull` rend aussi la liste des fichiers modifiés, pour T13 ;
  - `read_files(slug, sha)` : les fichiers de `tdb/<slug>/` à ce sha ;
  - `is_on_base(sha)` et `is_ancestor(ancien, récent)`, pour refuser un sha étranger ou plus ancien.
- Règles, chacune avec son test :
  - slug et chemins contrôlés : rien hors de `tdb/<slug>/`, ni `..`, ni chemin absolu, ni lien symbolique, ni fichier exécutable ;
  - écriture sur une branche `tdb/…` seulement, donc jamais sur `main` ni sur la base ; le sha à restaurer doit appartenir à la branche ;
  - PR vers la base seulement ; `close_pull` et `delete_branch` refusent une PR ou une branche qui ne vient pas de `tdb/…` ;
  - mise à jour de branche toujours avec `force: false`. Branche avancée entre-temps : erreur `BranchMoved`, aucune seconde tentative.
- Messages de commit en anglais et courts. Le module n'ajoute ni adresse email, ni nom de personne, ni lien de conversation. T12 et T13 suivent la même règle pour les textes qu'ils passent.
- Jeton : `config.TDB_GITHUB_TOKEN`, lu à l'appel. Absent : les écritures rendent l'erreur `RepositoryDisabled` avec un message français, les lectures marchent sans jeton, et l'app démarre. Aucune exception, trace ou ligne de journal ne contient le jeton ni l'en-tête `Authorization`.
- Erreurs de GitHub (401, 403, 404, 409, 422, 429, panne réseau) : une exception du module, avec un message français. 401 dit « jeton refusé », sans nouvel essai anonyme.
- `tests/fake_github.py` : faux GitHub en HTTP, en mémoire, sur le modèle de `tests/oidc_provider.py`. Il tient branches, commits, arbres, fichiers et PR, et sait simuler une fusion et un échec. Utilisable dans pytest, et par `python -m tests.fake_github --port <port>` pour T12 et T13.
- Pour le viser depuis une app servie : réglage `TDB_GITHUB_API_URL` posé par T01, `https://api.github.com` par défaut. T08 ajoute la garde : toute autre valeur est ignorée si `config.ENV.is_server`, pour que le jeton n'aille jamais ailleurs.
- Hors périmètre : quand commiter et qui tient le brouillon (T12), appel de la CI, contrôle des checks et bascule de version (T13), essai avec le vrai jeton (T18).

## Vérification
```bash
make lint
make test
uv run --frozen pytest tests/test_tdb_repository.py
uv run --frozen python -m tests.fake_github --help
```
- Parcours complet contre le faux GitHub : branche, deux commits, retour au premier, PR, fusion simulée, `is_on_base` vrai, branche effacée.
- Preuve négative 1 : écrire `../../.github/workflows/x.yml`, puis `../autre/app.js`, est refusé avant tout appel réseau. Retirer la garde de chemin, rouge ; la remettre.
- Preuve négative 2 : commiter sur `main` et sur la base est refusé. Retirer la garde de branche, rouge ; la remettre.
- Preuve négative 3 : jeton tiré au hasard dans le test, chaque erreur simulée, puis recherche de sa valeur dans `caplog` et dans le texte de l'exception. L'ajouter au message, rouge ; l'enlever.
- Preuve négative 4 : sur un serveur, `TDB_GITHUB_API_URL` étranger est ignoré. Retirer la garde, rouge ; la remettre.

## Fini quand
- Le parcours complet passe, sans aucun appel vers `api.github.com` : une fixture fait échouer tout appel hors du faux GitHub.
- Chaque règle et chaque erreur listée a un test.
- Le rapport donne la commande pour servir l'app contre le faux GitHub, que T12 et T13 reprennent.
- Le rapport note : « À faire par l'orchestratrice : poser le vrai jeton après la preuve de T02 ».
