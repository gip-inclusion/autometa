> **Vérifié par** — `.github/CODEOWNERS`, une fois `require_code_owner_review` coché. Le message « zone critique » demandé à l'agent : **personne**.

Zones critiques — toute modification de ces fichiers ou modules nécessite une relecture humaine.

Si tu touches à l'un de ces sujets, tu DOIS le signaler explicitement dans ta réponse avec la mention : « Ce changement touche une zone critique et nécessite une relecture humaine. »

Zones :

- `web/models.py` — Modèles SQLAlchemy (source de vérité du schéma). Toute modification génère une migration Alembic.
- `web/db.py` — Engine et session SQLAlchemy. Tout changement impacte chaque requête de l'application.
- `web/runner.py` — TaskRunner. Orchestre les agents, persiste les événements. Un bug ici casse toutes les conversations.
- `alembic/` — Migrations Alembic. Ne jamais modifier une migration existante, uniquement en ajouter.
- `web/agents/base.py` — Interface des backends agent et construction du system prompt.
- `docker-compose.yml`, `Dockerfile` — Infrastructure de déploiement. Impact sur la production.
- `cron.json` — Planificateur Scalingo, au même titre que le `Dockerfile`. Une ligne fausse ou manquante supprime un lot entier de tâches en silence : le conteneur démarre, ne trouve rien à faire, et sort en succès.
- `web/uploads.py` — Gestion des fichiers uploadés, scan antivirus. Surface de sécurité.
- `.claude/settings.json` — Permissions et skills de l'agent. Impact sur les capacités en production.
- `config/sources.yaml` — Credentials et URLs des sources de données.
- `web/access.py` — Table d'accès : qui peut faire quoi, lue par chaque route, par le magasin et par Slack. Une ligne trop large ouvre un geste à tout le monde.
- `web/can.py` — Comment une route nomme sa ligne de la table et ce qui répond à un refus. Une route qui n'en nomme aucune ne répond à personne.
- `web/identity.py` — Qui est la personne connectée et qui est admis à entrer. Un bug ici donne une identité à la mauvaise personne.

## Zones de criticité secondaire — intégrations externes

Les clients d'API et modules qui interagissent avec des systèmes extérieurs sont des points de fragilité : un crash ou une régression peut mettre à plat l'ensemble du logiciel (conversations bloquées, données incorrectes, timeouts en cascade).

- `lib/matomo.py` — Client Matomo (HTTP, retry, parsing de réponses)
- `lib/metabase.py` — Client Metabase (HTTP, retry, parsing de résultats SQL)
- `lib/datadog.py` — Client Datadog Logs (HTTP, token bucket partagé, retry)
- `lib/sources.py` — Résolution des credentials et URLs des sources
- `lib/api_signals.py` — Émission des signaux d'observabilité
- `lib/dashboard_api.py` — Façade des tableaux de bord. Contrat public et versionné : les TDB de production en dépendent et vivent hors du dépôt, aucun diff ne les voit. Retirer ou changer la signature d'une fonction casse des tableaux de bord vivants — l'élargir est sans risque.
- `web/s3.py` — Client S3 (stockage fichiers, sync)
- `web/notion.py` — Client Notion (publication rapports)
- `web/agents/cli.py` — Spawn et parsing du subprocess Claude CLI

Toute modification de ces modules doit :

- Être couverte par des tests avant et après le changement
- Ne pas introduire de régression sur le format des réponses ou des signaux
- Faire l'objet d'une validation manuelle si le comportement observable change (nouveau format de réponse, modification du retry, changement de timeout)
