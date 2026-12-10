# Matometa

Assistant analytics pour l'Inclusion (Matomo + Metabase → analyses en français).

```bash
make setup     # Environnement de développement complet (idempotent)
make doctor    # Diagnostic — une phrase actionnable par panne
make dev       # Serveur local (lance autometa)
make test      # Suite unit hermétique (aucun service requis)
make test-cov  # unit + integration + couverture fusionnée (Postgres + Redis requis)
make e2e       # Parcours de navigateur Playwright (exige une application servie)
make hooks     # Installe le hook git pre-commit (lint + suite unit)
make lint      # ruff check + format check
make format    # Auto-format
make migrate   # Migrations Alembic
make catalog   # Régénère les instantanés knowledge/catalog/ depuis les bases (identifiants requis)
make lint-js   # Biome sur web/static (JS et CSS) — le front n'a aucun test
make paved-road-status  # État du parcours, verdict de chaque critère
make ci        # lint + lint-js + security + migrations + test-cov + diff-cover
```

**Agent factice** — `AGENT_BACKEND=fake make dev` sert l'application avec un agent qui répond sans modèle, selon des marqueurs dans le message (`web/agents/fake.py`). C'est le serveur à utiliser pour essayer l'interface en local et pour `make e2e`, dont les parcours qui jouent un tour sont sautés sans lui. Il est refusé hors local. Lui donner sa propre db Redis (`REDIS_URL=redis://localhost:6379/<n>`) : la file des tours est partagée par db, et un serveur au vrai moteur branché sur la même db jouerait ses tours avec le vrai Claude.

Architecture et flux de données : `.claude/ARCHITECTURE.md`.

Conventions de code : `.claude/rules/code.md`. Tests (pytest, pytest-mock, parametrize, factories) : `.claude/rules/tests.md`.

Après chaque tâche impliquant du code Python, relire `.claude/rules/` et vérifier que le code produit respecte toutes les conventions avant de considérer la tâche terminée. Corriger les violations trouvées sans attendre qu'on te le demande.

**Clarté de la demande** — Avant de répondre ou d'agir, se demander si la demande est claire (périmètre, résultat attendu). Si elle est ambiguë, demander à l'utilisateur de préciser plutôt que deviner ; si elle est claire, agir sans question superflue.

## Contexte métier

IAE (insertion par l'activité économique) — programme français d'emploi avec trois types d'acteurs :

- **Candidats** (demandeurs d'emploi) — Ont besoin d'un diagnostic pour obtenir un « pass IAE » valable deux ans. Candidatent via des prescripteurs ou en autonomie.
- **Prescripteurs** — Accompagnent les candidats. Les « prescripteurs habilités » peuvent réaliser des diagnostics et délivrer des pass.
- **Employeurs** (SIAE) — Structures employant les titulaires de pass. Nécessitent un conventionnement annuel.

**Bizdev / funnel AARRI** : pour tout terme d'étape bizdev (acquisition, activation, déploiement, rétention, adoption, référence, impact, pénétration, power user, maturité, acte métier…), consulter `knowledge/bizdev/glossaire.md`. Sans produit dans le contexte, appliquer la définition **générale** ; avec un produit (La plateforme de l'inclusion (ex-Emplois), RDV-Insertion, Dora, Mon Récap, Le Marché), la définition **opérationnelle du produit**.

**Sources de données** — le choix de la source à interroger, l'ordre de priorité quand deux consignes divergent et le garde-fou d'accès vivent dans `AGENT.md` (sections « Sources de données » et « Quand deux consignes divergent »), injecté tel quel dans le prompt de l'agent de production. Ne pas les recopier ici : une copie diverge, et l'agent lit les deux fichiers. Le choix des tables d'`autometa_tables_db` vit dans le skill `autometa_tables_db`. `make test` vérifie ces règles (`lib/knowledge_lint.py`).

## Tableaux de bord interactifs

- Création **uniquement** via le skill `create_dashboard` (`--adopt` pour enregistrer un dossier existant). Jamais d'écriture directe dans `data/interactive/` pour un nouveau TDB.
- Plusieurs territoires ou entités sur un même écran → **TDB multi-sources** (une déclinaison par lien `?q=<jeton>`, un seul cron), à proposer puis à créer avec `--multi-source` **seulement après accord explicite**. Déclinaisons via `update_dashboard --add-variant`. Voir `docs/interactive-dashboards.md` § Mode multi-sources.
- Un `cron.py` ne tourne **que** si le TDB est enregistré avec `has_cron` — le système de cron lit la table `dashboards`.
- Persistance de données : schéma `dashboard_storage` de la DB applicative — frontend via `POST /api/query` `{source: "dashboard_storage", sql, params}`, agent et `cron.py` via `lib.dashboard_api.query_storage` (la façade, seul import autorisé dans un TDB). Voir `docs/interactive-dashboards.md` § Persistance.
- En prod, un hook de garde bloque les écritures **Edit/Write** hors de `data/`, `.claude/` et `/tmp`. De toute façon `web/`, `lib/`, `knowledge/`, etc. sont baked dans l'image : toute modification (y compris via Bash, non couvert par le hook) est éphémère et perdue au redéploiement.
- Scratchpad → `/tmp/$AUTOMETA_CONVERSATION_ID/`, jamais la racine de `/tmp`. Fichiers one-off téléchargeables (csv, xlsx…) → racine de `data/interactive/`, jamais de `.html` hors TDB.

## Sites web

Tableau des sites (nom, URL, ID Matomo, fiche knowledge) : `AGENT.md`, section « Sites web » — seule référence, vérifiée par `make test`.

## Chemins clés

| Chemin | Rôle |
|---|---|
| `config/sources.yaml` | Configuration des sources de données |
| `knowledge/sites/` | Contexte par site — lire avant de requêter |
| `knowledge/matomo/README.md` | Référence API Matomo |
| `data/cache/matomo/` | Baselines Matomo par site (synchro quotidienne depuis PostgreSQL) |
| `data/cache/metabase/` | Inventaire cartes et dashboards Metabase (synchro quotidienne) |
| `knowledge/data_inclusion/README.md` | Architecture pipeline data·inclusion (dbt layers, sources, traçabilité) |
| `DATABASE_URL` (PostgreSQL) | Conversations, rapports, files d'attente agent, etc. |
| `data/interactive/` | Fichiers téléchargeables (servis à `/interactive/`) |

## Dépôts GitHub

Dépôts et branches des produits : `AGENT.md`, section « Dépôts GitHub ».

## Session Ledger

| Date | Type | Summary | Lesson |
|------|------|---------|--------|
| 2026-09-18 | feat | verify_dashboard via paved road contract-first (branche alexis/feat/viz-quality-paved) : 14 DOD, 12 démontrés, lentille convergée en 3 passes | Dans un worktree git, le hook pre-commit échoue : GIT_INDEX_FILE absolu fait écrire tests/test_lint_baseline.py dans l'index réel — committer depuis un clone ordinaire hors /tmp. Un Chart.js/Plot vide dessine ses axes : juger les séries, pas les pixels. |
| 2026-10-16 | fix | Review #230 (cdarnispro) : polices/images/médias en avertissement + écho CORS ignoré (le gabarit officiel passe) ; Chart.js jugé sur la valeur calculée de l'axe des valeurs (horizontal, `parsing`) ; axes D3 (`g.tick`, `path.domain`) écartés. Tests contre Chart.js 4.5.1 et D3 7.9.0 réels servis hors réseau (`browser/fixtures`). Preuve Docker : non root + /dev/shm 64 Mo OK, image +919,6 Mo | Sur Chart.js réel, une barre null n'a **pas** de `skip` (seuls ligne/radar le posent) et un camembert lit null comme 0 : `!el.skip` seul laisse passer `[null, NaN]` — sonder la vraie lib avant de reprendre une suggestion de review. Image fraîche : `.venv/bin/python skills/…` → `No module named 'lib'` (`uv sync --no-editable` avant COPY) ; c'est le `uv run` du CMD qui réinstalle en editable. Hook pre-commit : le clone ordinaire doit être **hors /tmp** (la garde d'écriture autorise /tmp, test_hook_settings échoue). |
| 2026-10-16 | fix | Port vers #230 des apprentissages de #228 : Chromium sur Scalingo (apt-buildpack + `Aptfile` + `bin/install_playwright_browser.sh` via `post_compile`), code 2 « audit impossible » si le navigateur ne démarre pas, graphiques d'onglets inactifs comptés, séries et libellés Chart.js jugés, isolation de `test_lint_baseline` | L'`Aptfile` de #228 cassait le build sur scalingo-24 : `libasound2` y est un paquet virtuel sans candidat (renommé `libasound2t64`) — `libasound2-dev` existe sur les deux stacks. Rejouer le vrai `apt-buildpack/bin/compile` dans `scalingo/scalingo-2x` (non root, `HOME=/app`, puis runtime sans/avec `.profile.d`) prouve un build sans déployer. Ne lister que les libs que `ldd` dit manquantes : chaque paquet est réinstallé sous .apt, devant celles du système. Un jeu de données Chart.js sans `label` dessine « undefined » en légende. pre-commit met de côté les modifs non indexées mais pas les fichiers non suivis : un test non suivi qui dépend d'un fichier modifié échoue au commit. |
| 2026-11-04 | feat | Mention d'un job dans le chat (`@nom`, branche feat/mentions-jobs) : consigne, 3 derniers runs et extrait de la dernière sortie réussie joints au prompt (borné, 3 jobs max), relance seulement après « oui » via `launch_job.py --relaunch`, autocomplétion `@` dans la saisie | La lentille a trouvé ce que les tests figeaient : la dernière sortie réussie cherchée parmi les 3 runs listés seulement. Ne pas appeler un service externe entre le contrôle `needs_response` (409) et sa mise à True : deux envois passent. Le hook pre-commit du dépôt principal appelle `pre-commit` hors venv : committer avec `PATH=$PWD/.venv/bin:$PATH`. `make paved-road-advance CMD=…` casse sur les guillemets doubles et refuse `-p` : sélectionner par `-k dod_N_`. Les tests `browser/test_variants.py` et `test_guide_banner.py` échouent aussi sur main en local (pas de S3 ni de données) ; la suite d'intégration ne tient pas `-n 4` sur une seule base. |
| 2026-11-04 | feat | Tags des jobs (branche feat/tags-jobs) : table `job_tags` sur le vocabulaire commun, facette Nature, « agent » semé comme terme proposé, filtre / tri / éditeur sur `/jobs` ; 8 DOD démontrés | Le service de jobs n'expose aucune métadonnée éditable : tout ce qui décore un pipeline vit côté Autometa, clé = id de pipeline sans FK. Tout nouveau porteur de tags doit entrer dans `assigned_tag_ids` (lib/tag_sync.py), sinon la synchro Notion supprime en cascade ses assignations. Playwright contre htmx : attendre la fin du settle après un swap, sinon le `change` part avant que htmx ait branché le nouvel élément. Un worktree n'a pas `pre-commit` dans le PATH : exporter `.venv/bin`. |
| 2026-11-05 | feat | Agents (#277, #278, #279) : un job rend des envois structurés, Autometa les livre vers une liste fermée de destinations, après sous-agents Ollama Cloud | Sur Scalingo il n'y a pas de `.venv` : un skill se lance en `python -m <module>`. Sur l'API directe d'Ollama Cloud les noms n'ont pas le suffixe `-cloud` (`clef:27b`), source `https://ollama.com/api/tags`. Hook pre-commit : committer depuis un clone hors de `/tmp`. |
| 2026-11-10 | refactor | Revue de #277 (louije) : état des agents en base (5 tables, migration 046795c5db73), livraison en file d'attente par phases, code et format `pdi.agent/1` en anglais, modes `{can_publish, review_required}` | Un état partagé que plusieurs processus réécrivent va en base, pas en JSON sur S3 : contrainte d'unicité, `UPDATE … WHERE status RETURNING` pour prendre un envoi une fois, verrou consultatif par agent. La confirmation par message ultérieur est une garde, pas une barrière : l'agent de chat contrôle son environnement. |
| 2026-11-11 | feat | Page `/agents` (idée de la revue de #277, § 1.1 et § 3) : liste, page d'un agent, file de relecture, Approuver et Refuser par route web authentifiée par la session (propriétaire ou admin, même `agent_delivery.approve` que le skill) | Le dépôt n'avait aucune garde CSRF : une route POST qui décide se protège par `Sec-Fetch-Site: same-origin` ou un `Origin` égal à `Host`. `get_db()` valide en sortie et détache ses objets : rendre le gabarit dans la session, ou lui passer des dicts. #277 fusionnée par squash : fusionner main dans la branche empilée donne des conflits ajout/ajout sur des fichiers identiques, prendre `--ours` après avoir vérifié que `git diff <base> origin/main` est vide. |
| 2026-11-11 | fix | #276 à jour de main (fusion) : `@agent-<slug>` (job d'un agent #277) renvoie au skill agents (`propose-launch`) au lieu de `launch_job.py --relaunch` | Depuis #277, un pipeline peut appartenir à un agent : le relancer à nu saute ses préparations et son run n'est jamais collecté ni livré. Toute nouvelle voie de lancement doit passer par `agents` si le pipeline est dans `agents` ou `agent_runs`. Preuve navigateur en local : le port 8000 peut être pris par un autre service, servir sur un autre `WEB_PORT` et poser `E2E_BASE_URL`. |
| 2026-11-11 | fix | #275 après #277 : fusion de main, `7ea3ca35e0b1` re-chaînée sur `046795c5db73` (tête unique), `make ci` vert | Deux branches qui posent chacune une migration sur le même parent donnent deux têtes alembic sans conflit git : la branche non fusionnée re-chaîne sa propre migration après la fusion, jamais celle de main. Le tag « agent » et la table `agents` désignent la même chose (un pipeline qui est un agent) sans se lier : un agent dont le prompt change obtient un nouveau pipeline, non tagué. |
| 2026-11-13 | fix | PR #291 débloquée : merge (pas de rebase) de 23 commits d'`origin/main`, sans conflit ni seconde tête alembic ; agent retiré : plus de boutons de décision ni de compte « À relire » (revue YannickPassa) | Les fils CodeQL d'une PR sont résolus par le bot lui-même quand l'alerte passe `fixed` : vérifier `resolvedBy` avant de chercher à les résoudre. La conversation bloquante restante était humaine. `review_queue` et `agent_rows` doivent partager le même filtre `Agent.status == "active"`. |
| 2026-11-16 | fix | Revue #291 (Yannick, 15/11) : décision refusée en 409 côté serveur pour un agent retiré ; compte « À relire » dérivé de la file (`Counter`) ; parcours navigateur du repli `Origin == Host` | Le job CI « Parcours de navigateur » vise `127.0.0.1:8000`, jamais une review app : un test `browser/` ne prouve rien du routeur Scalingo ni d'oauth2-proxy tant qu'on ne le relance pas avec `E2E_BASE_URL` et le secret `REVIEW_APP_HTPASSWD`. Le client de requêtes de Playwright n'envoie pas `Sec-Fetch-Site` : il simule bien un navigateur ancien. Le ruleset de `main` exige la résolution des fils : un fil laissé ouvert suffit à mettre la PR en `blocked`. |
| 2026-11-16 | fix | Revue #276 (Yannick) : contexte des mentions borné à 5 s dans `send_message`, tête d'artefact lue en flux, tour libéré sur erreur imprévue ; `--relaunch` refusé pour le job d'un agent ; commandes en `python -m` ; autocomplétion limitée aux noms mentionnables | Un `except Exception` neuf fait échouer `test_lint_baseline` (dette gelée en hausse). Avant `runner.submit`, mieux vaut libérer le tour (`end_turn`) dans un `finally` et laisser l'erreur remonter que l'absorber. `asyncio.wait_for` sur `run_in_thread` borne l'attente de la requête, pas le thread : garder aussi des délais courts sur chaque appel. |
| 2026-11-16 | fix | #291 à jour de main (fusion, conflit ledger seul, une tête alembic) ; revue critique du diff : aucun bloquant, parcours `test_agents_origin` resserré (le corps distingue le 403 de la garde d'un refus du proxy) | Un test de garde par code HTTP seul passe aussi quand le proxy refuse : vérifier le corps. La review app de #291 plante au déploiement (`crashed-error`) alors que celles de #305 et #271 passent : le fil `Origin == Host` attend une review app saine et `REVIEW_APP_HTPASSWD`. |
| 2026-11-18 | fix | #291 à jour de main en deux fusions sans conflit (#280, #306, #308, puis #307, #305 arrivées pendant la CI), une tête alembic `3c5d8e1f9a72` ; unit 3350, intégration 1300, parcours navigateur 110 verts en local | `gh` n'est pas connecté sur pop-os : l'API passe par `GH_TOKEN` tiré de `git credential fill`. Le hook pre-commit exige le `.venv` activé, sinon `pre-commit` est introuvable. |
| 2026-11-19 | feat | Agents : restauration des comportements natifs (Slack et Notion par les connecteurs d'Autometa) — liste fermée des destinations du dépôt, `AGENT_DESTINATION_TARGETS`, `AGENT_SLACK_BOT_TOKEN` et `autonomous_allowed` retirés ; chaque destination porte `channel` et `target` ; appartenance au canal vérifiée à l'envoi (`users.conversations`) ; colonnes Notion remplies par nom ; rejeu de l'export du 19/11 en test | Une garde du dépôt doublait les droits des connecteurs : la frontière tient mieux aux droits réels (app membre du canal, base partagée avec l'intégration) plus la cible figée dans la config confirmée. En YAML, `target: #canal` est un commentaire : écrire le nom sans `#` ou entre guillemets. Un faux identifiant Slack doit avoir le format réel (`C` + 9 caractères et plus), sinon la validation le refuse. Les tests d'intégration exigent pgvector : construire `Dockerfile.db`, pas l'image postgis seule. |
| 2026-11-23 | fix | Revue de #328 (YannickPassa, louije) : `autonomous` rouvert agent par agent par PR (`config/agent_autonomous.yaml`), canal des alertes refusé comme cible (proposition et envoi), confirmation = oui explicite, un seul `users.conversations` par passe de `send_pending`, `ratelimited` = attente sans essai consommé | Le dépôt n'a pas d'outil de mutation : muter chaque garde à la main (remplacer la condition par `False`) et relancer les tests ciblés révèle les gardes mortes (un `bool(...)` jamais faux) et les branches sans test. Un `run_cli` qui lit `capsys` avale aussi stderr : lire le refus avec `cli.main` directement. |
| 2026-12-08 | fix | Alerte run-agents du 08/12 (run 29d023bd, `deliveries[3]` : key hors format) : une `key` libre du worker (accents, majuscules, espaces, >80) est ramenée à un slug avant validation au lieu de faire refuser tout le run ; clé valide inchangée, clé longue tronquée avec un hash, clé vide retirée (branche fix/agents-deliveries-key) | Un run refusé est définitif (`collect` ne reprend que `launched`) : seule une relance du job le rattrape, avec une sortie différente. Le contrat de sortie est figé dans le `system_prompt` stocké de chaque agent : le modifier n'atteint les agents existants qu'à leur prochaine mise à jour. La base `autometa_test` partagée entre worktrees dérive de schéma : lancer l'intégration sur un conteneur `autometa-natif-db` jetable. |
| 2026-12-10 | fix | Revue de #357 (YannickPassa) : collisions de slugs dans un run départagées par un suffixe tiré de la graphie (une clé déjà propre garde le slug), d'un run à l'autre le slug reste la clé ; logs sans la clé ; hash des clés longues sur le slug ; clé `null` retirée et clé numérique écrite en texte ; toute clé texte passe par le slug ; repli NFKD → ASCII commun dans `lib/ascii_text.py` (4 copies) | Une collision entre runs n'est pas détectable sans la clé brute (non stockée) : la graphie différente d'une même production et une autre production au même slug sont indiscernables, et refuser contredirait le hash sur le slug. Dans le hook RTK, `git commit -qam` ou un message avec guillemets doubles peut être rejeté (`unexpected argument`) : passer le message par `git commit -F`. |
