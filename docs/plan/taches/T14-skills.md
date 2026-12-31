# T14 · Skills et consignes de l'agent

## But
L'agent du chat crée, modifie, contrôle et propose un TDB lu en direct sans aide d'un développeur. Sans ces skills, il continuerait d'écrire un `cron.py`.

## Contexte
- `HORS/recherche/existant.md`, sections 2.3, 2.4 et 2.13, constats X2, X5 et X13, choix CH4, CH8 (remplacé par D8), CH9, CH10 et CH15.
- Fonctions à brancher, sans les réécrire : `open_draft` et le fichier `tdb-request.json` (T12), `propose` (T13), commande L1 (T03), moteur (T04), gabarit `docs/dashboard-template-live/` (T05). Lire ces rapports.
- L'agent n'a aucun réglage `TDB_*` (T02). Un skill ne commite pas et n'enregistre pas : il demande à l'app par `tdb-request.json`.
- En production, un skill se lance par `python`, sans `uv` ni `.venv`.
- L'essai de T11 dit où l'agent s'est trompé sans skill : lire `docs/plan/constats/s1.md` s'il existe.

## Périmètre
- `skills/create_dashboard/` : option `--live`. Ouvre un brouillon depuis le gabarit dans le dossier de travail, jamais dans `data/interactive/`. Sans l'option, rien ne change. Slug déjà pris : refus actuel.
- `skills/update_dashboard/` : pour un TDB de mode `live`, ouvre ou reprend le brouillon. Tenu par une autre conversation : dit par qui, depuis quand, et donne le lien de la PR. Pour un TDB de mode `cron`, rien ne change.
- `skills/check_dashboard/` (nouveau, `SKILL.md` et `scripts/check_dashboard.py`) : valide le manifeste, passe L1 (D17), essaie chaque requête par `engine.execute`, avec l'accès en lecture de l'agent. Rend du JSON : nombre de lignes, durée, erreur en français avec le fichier et la correction attendue. Aucune ligne de données dans la sortie.
- `skills/verify_dashboard/` et `lib/dashboard_quality.py` : pour un dossier qui a un `tdb.json`, le serveur local répond à `/api/tdb/<slug>/q/<requête>` par `engine.execute`, sur 127.0.0.1 seulement. Même format de réponse et d'erreur que l'app.
- `lib/tdb_requests.py` : écrit `tdb-request.json`, attend `tdb-reply.json` 60 s, puis erreur claire. Actions `open`, `save`, `propose` et `close`, au format du README. Une réponse dont l'`id` n'est pas celui de la demande est ignorée.
- `web/tdb/drafts.py` : ajoute les actions `propose` et `close`, qui appellent les fonctions de T13 au nom de la personne du tour. Seul changement permis dans ce fichier.
- Ordre écrit dans les skills : créer ou reprendre, écrire, `check_dashboard`, `verify_dashboard`, aperçu, puis PR **seulement après une demande explicite de l'utilisateur**, dans un message ultérieur. `close` aussi, sur demande explicite d'abandon. L'agent ne fusionne jamais. Une erreur de contrôle se corrige avant de finir la réponse : l'agent ne rend pas la main sur un SQL refusé sans avoir essayé de le mettre en conformité (D26).
- `skills/autometa_tables_db/SKILL.md` : paramètres liés dans un manifeste, `cast(:nom as type)`, `:today`.
- Les skills décrivent aussi `export`, `embeddable`, `scope_column` et la requête de liste. `check_dashboard` signale, sans échouer, un TDB qui ne pourrait pas être publié, avec la raison.
- `AGENT.md` : quand utiliser `--live` (l'utilisateur demande un TDB à jour en direct), adresse du brouillon à montrer, aucun secret ni donnée personnelle dans `tdb/`, dépôt public. Renvoyer aux skills au lieu de recopier leurs règles.
- `docs/interactive-dashboards.md` : section « TDB lus en direct ».
- Décision : D17. Hors périmètre : publication et skill `publish_dashboard` (T15), essai réel dans le chat (T18), source Notion (T17), dette ancienne de `lib/dashboards.py`.

## Vérification
```bash
make lint && make test
uv run --frozen pytest tests/test_dashboard_skill_scripts.py tests/test_check_dashboard.py tests/test_dashboard_quality.py tests/test_knowledge_consistency.py
uv run --frozen pytest -m integration tests/test_check_dashboard.py tests/test_tdb_requests.py
uv run --frozen python -m tests.tdb_warehouse
uv run --frozen python skills/check_dashboard/scripts/check_dashboard.py tdb/demo
make browsers && uv run --frozen pytest browser/test_verify_dashboard.py -m browser
```
- `check_dashboard` et `verify_dashboard` tournent dans l'environnement filtré de T02, sans réglage `TDB_*` (test par sous-processus).
- Parcours en local, sans modèle, contre l'app locale du README : `--live`, écriture, contrôle, aperçu, proposition, avec le faux GitHub de T08.
- Preuve négative 1 : une requête avec `query_to_xml`, une écriture dans un `WITH` et `current_date` sont refusées par `check_dashboard` ; retirer l'appel à L1, test rouge ; le remettre.
- Preuve négative 2 : une demande sur le brouillon d'une autre conversation est refusée ; retirer la garde, test rouge ; la remettre.
- Preuve négative 3 : un TDB dont une requête échoue ne passe pas `verify_dashboard`.

## Fini quand
- Le parcours local va de la création à la PR sans modifier un fichier à la main hors du dossier de travail.
- Les tests des skills pour les TDB actuels restent verts.
- Chaque message d'erreur de L1 vu par l'agent dit quoi changer.
- Le rapport donne à T18 les deux messages à envoyer dans le chat : création, puis modification.
