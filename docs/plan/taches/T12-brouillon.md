# T12 · Brouillon dans le chat

## But
L'utilisateur voit son TDB à côté de la conversation, le modifie tour après tour et revient en arrière, sans toucher à la version interne.

## Contexte
- `HORS/recherche/existant.md`, sections 2.1, 2.2, 2.8, 2.9 et 2.13, constats X1 à X5, choix CH11, CH14 à CH16.
- Commit, branche et relecture d'un sha : `web/tdb/repository.py` (T08). Moteur, lecteur, CSP : T04 et T07. Registre signé : T01. L1 : T03. Lire leurs rapports.
- Dossier de travail de l'agent : `conversation_workdir` (`web/agents/cli.py`). Il est vidé à chaque déploiement.
- L'agent n'a ni `TDB_GITHUB_TOKEN` ni `TDB_REGISTRY_KEY` : seule l'app commite et enregistre.

## Périmètre
- `web/tdb/drafts.py` :
  - `open_draft` : ouvre le brouillon d'un slug pour une conversation et copie la version interne, ou le gabarit, dans `<dossier de travail>/tdb/<slug>/`. Slug déjà tenu ailleurs : refus qui dit par qui, depuis quand, et donne la PR.
  - `save_draft` : lit ce seul dossier, valide le manifeste, passe L1, commite, dépose les fichiers sous `tdb/<slug>/<sha>/`, enregistre les requêtes signées, annonce le changement par le canal Redis des TDB. Aucun fichier changé : aucun commit. Échéance de 30 s vérifiée avant chaque appel GitHub ou S3 : aucun appel ne part après elle.
  - `restore_draft` : recrée le dossier depuis le dernier commit s'il manque, au début du tour.
  - `revert_draft` : nouveau commit qui reprend l'état d'un tour, et remplace le contenu du dossier de travail par cette version. Aucun historique réécrit. Refusé en 409 si un tour est en cours.
- Manifeste invalide ou SQL refusé (D26) : c'est à l'agent de le mettre en conformité. Il reçoit les erreurs dans `tdb-reply.json` et corrige dans le même tour. S'il reste une erreur en fin de tour, le commit se fait, l'aperçu garde la dernière version valide avec le message, et le contrôle est rejoué au tour suivant : ses erreurs sont jointes au prompt de l'agent, avec la consigne de les corriger d'abord. Le SQL refusé n'est jamais enregistré dans le registre ni exécuté. Test : tour au SQL refusé, puis le prompt suivant contient l'erreur.
- Fichiers admis, le dépôt étant public (D8) : `tdb.json`, `sql/*.sql`, `index.html`, `*.js`, `style.css`, et dans `vendor/` les `.js`, `.css`, `.woff2`, `.svg`, `.png`, `.jpg` et `.geojson`. Tout autre fichier (`.csv`, `.json` de données) bloque le commit, avec un message qui le nomme.
- Liens symboliques, chemins hors du dossier, fichiers de plus de 5 Mo : refusés.
- `web/runner.py` : `restore_draft` avant l'agent, `save_draft` dans `_finish` **avant** `close_turn`, 30 s au plus, jamais quand `outcome` vaut `SHUTDOWN`. Un échec (GitHub, S3, délai) n'empêche jamais la clôture du tour : message à l'utilisateur, nouvel essai au tour suivant.
- Aperçu pendant le tour, sur demande de l'agent (CH15) : l'agent dépose `tdb-request.json` dans son dossier de travail, l'app le lit chaque seconde pendant le tour, agit, puis écrit `tdb-reply.json`. Format des deux fichiers : README. Action `open` : appelle `open_draft`. Action `save` : appelle `save_draft`, et le slug doit être le brouillon de cette conversation. T14 ajoute `propose` et `close`. Une demande dont l'`id` est déjà traité est ignorée.
- `web/routes/tdb_drafts.py` : `/tdb/draft/<conversation>/<slug>/`, liste des versions, retour arrière. Paramètre de route `conv_id`, règles existantes `("read", "conversation")` et `("write", "conversation")` (D9). `dashboard_slug` (`web/routes/query.py`) reconnaît cette adresse. Une requête d'API dont la version est celle d'un brouillon passe par le même droit de lecture.
- `web/csp.py` : politique de T07 pour le brouillon, `connect-src` limité à `/api/tdb/<slug>/` et `/tdb/draft/<conversation>/<slug>/`. T16 touche aussi ce fichier.
- Panneau : `dashboard-panel.js`, `dashboard-page.js` (adresse, liens, `mayWrite` ignore `POST /api/tdb/`), `explorations.html` (bouton « Version précédente », lien de la PR), adresses dans `web/stores/dashboards.py`, `web/dashboard_context.py`, `web/conversation_html.py`, `lib/answer_html.py`.
- `web/agents/fake.py` : marqueur `[draft]` qui écrit un TDB inventé, `[draft:2]` qui le modifie.
- Sans jeton GitHub : le chat marche comme avant, l'aperçu dit que l'enregistrement est indisponible.
- Décision : D9. Hors périmètre : PR, fermeture et mise en ligne (T13), skills et `AGENT.md` (T14), preuve sur l'app de test (T18).

## Vérification
```bash
make lint && make lint-js && make test
uv run --frozen pytest -m "integration or e2e" tests/test_tdb_drafts.py tests/test_tdb_drafts_runner.py
# app locale : réglages du README, plus TDB_GITHUB_TOKEN factice et TDB_GITHUB_API_URL vers le faux GitHub
uv run --frozen python -m tests.fake_github --port <port> &
uv run --frozen python -m tests.tdb_warehouse
make dev &
E2E_BASE_URL=http://127.0.0.1:<port> uv run --frozen pytest browser/test_tdb_draft.py browser/test_dashboard_panel.py -m browser
```
- GitHub est simulé par `tests/fake_github.py` (T08). `browser/test_tdb_draft.py` se saute si `TDB_ENABLED` est faux sur la cible.
- Parcours : deux tours, deux commits, retour au premier ; la version interne de `demo` n'a pas changé. Puis un tour sans modification : aucun commit, le retour arrière tient.
- Preuve négative 1 : un tiers sans accès à la conversation ne lit ni la page, ni l'API du brouillon ; un lecteur ne revient pas en arrière. Retirer chaque garde, voir le test rouge, la remettre.
- Preuve négative 2 : un SQL refusé par L1 n'entre pas dans `tdb_queries` ; retirer l'appel à L1, test rouge ; le remettre.
- Preuve négative 4 : un `.csv` dans le dossier bloque le commit ; retirer le filtre, test rouge ; le remettre.
- Preuve négative 5 : depuis la page du brouillon, un appel externe et un appel à `/api/query` sont bloqués.
- Preuve négative 3 : GitHub en panne, le tour se clôt et le suivant démarre.

## Fini quand
- Le parcours passe au navigateur, avec un aperçu mis à jour sans rechargement visible.
- Deux tours ne se chevauchent jamais pendant un commit (test).
- Les tests du panneau pour les TDB actuels restent verts.
- Le rapport porte la mention « zone critique » pour `web/runner.py`.
