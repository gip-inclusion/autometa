# Autometa

Assistant IA pour l'analyse des données métier de la PDI.

Autometa combine les APIs **Matomo** (analytics web) et **Metabase** (données métier) pour répondre aux questions sur l'usage des services numériques de la PDI.

## Fonctionnalités

- **Conversations en langage naturel** — Posez des questions sur le trafic, les candidatures, les utilisateurs
- **Requêtes automatisées** — L'agent écrit et exécute des scripts Python pour interroger les APIs
- **Rapports structurés** — Génération de rapports Markdown avec graphiques Mermaid
- **Base de connaissances** — Documentation des sites, métriques et tables de données

## Structure du projet

```
.
├── knowledge/           # Base de connaissances (Markdown)
│   ├── sites/           # Documentation par site (plateforme-ex-emplois.md, pilotage.md, etc.)
│   ├── matomo/          # Référence API Matomo
│   ├── metabase/        # Référence API et tables Metabase
│   └── stats/           # Métriques et indicateurs dans Metabase
│
├── skills/              # Compétences de l'agent (skills Claude Code)
│   ├── matomo_query/    # Interrogation API Matomo
│   ├── metabase_query/  # Interrogation API Metabase
│   ├── save_report/     # Sauvegarde de rapports
│   └── sync_*/          # Synchronisation des données de référence
│
├── web/                 # Application web FastAPI
│   ├── agents/          # Backends agent (CLI, SDK)
│   ├── routes/          # Endpoints API et pages HTML
│   ├── templates/       # Templates Jinja2
│   └── static/          # CSS, JS, assets
│
├── data/                # Données runtime (gitignored)
│   ├── scripts/         # Scripts one-off générés par l'agent
│   └── interactive/     # Fichiers téléchargeables (servis à /interactive/)
│
├── reports/             # Rapports générés
│
├── CLAUDE.md            # Instructions projet + prompt agent
└── docker-compose.yml   # Déploiement production
```

## Extensibilité

### Ajouter des connaissances

Les fichiers Markdown dans `knowledge/` sont lus par l'agent en fonction de la requête.
L'agent utilisera automatiquement ces informations pour contextualiser ses réponses.

### Créer un skill

Les skills sont des instructions réutilisables pour l'agent. La structure reprend [la spécification officielle](https://agentskills.io/) :

```
skills/mon_skill/
├── SKILL.md             # Instructions (lu par l'agent)
└── scripts/
    └── mon_script.py    # Code Python appelable
```

### Modifier le comportement de l'agent

Le fichier `CLAUDE.md` contient le system prompt. Sections clés :

- **Domain Context** — Vocabulaire métier (IAE, SIAE, prescripteurs, etc.)
- **Query Workflow** — Processus de réponse aux questions
- **Presenting Options** — Format des boutons d'action
- **Container Environment** — Chemins et restrictions en production

## Installation locale

### Prérequis

- Python 3.14+ et [uv](https://docs.astral.sh/uv/)
- Docker, en marche : PostgreSQL, Redis et RustFS tournent en conteneurs
- Node.js 20+ : la CLI Claude Code, et Biome — seul filet du front
- Clés API : `MATOMO_TOKEN`, `METABASE_USER`, `METABASE_PASSWORD`

### Setup

```bash
git clone https://github.com/gip-inclusion/autometa.git
cd autometa

npm install -g @anthropic-ai/claude-code
make setup
```

`make setup` fait tout le reste : dépendances Python, `.env` depuis `.env.example`, conteneurs,
migrations, les deux hooks git, les dépendances du front, puis `make doctor`. Ce diagnostic
**nomme ce qui manque et le geste qui le répare** — c'est lui qui fait foi, pas cette page.

Un outil reste à installer à la demande, parce qu'il est lourd et qu'aucun parcours n'en dépend :
`make browsers` pose le navigateur des tests `browser/` — et `make e2e` le fait pour vous.

Éditez ensuite `.env` avec vos credentials, puis `make dev`. L'interface est sur
http://127.0.0.1:5000

### Développer avec le parcours paved road

```bash
make claude
```

Le parcours vit dans un plugin du dépôt : cette cible seule charge `/paved-road:paved-road` et ses
sous-agents. Un `claude` lancé à la main ne les a pas. Voir `docs/paved-road/l1-attestation.md`.

### Configuration

Toutes les variables sont documentées dans `.env.example`. Voici les groupes principaux :

| Groupe | Variables | Requis |
|--------|-----------|--------|
| **Agent** | `AGENT_BACKEND`, `CLAUDE_CODE_OAUTH_TOKEN` | Oui |
| **Web** | `ADMIN_USERS`, `BASE_URL` | Oui |
| **Base de données** | `DATABASE_URL` | Oui (PostgreSQL requis) |
| **S3** | `S3_BUCKET`, `S3_ENDPOINT`, `S3_ACCESS_KEY`, `S3_SECRET_KEY` | Non (fichiers locaux) |
| **Sources de données** | `MATOMO_API_KEY`, `METABASE_*_API_KEY`, `NOTION_TOKEN`, `GRIST_API_KEY` | Selon `config/sources.yaml` |
| **Claude CLI** | `CLAUDE_CLI`, `CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY` | Quand `AGENT_BACKEND=cli` |
| **Environnement** | `AUTOMETA_ENV` (`prod` / `staging` ; `review` auto sur les review apps ; `dev` par défaut) | Scalingo / PaaS |
| **Connexion** | `AUTH_MODE`, `OAUTH2_PROXY_*` | Sur Scalingo (voir `docs/authentification.md`) |

## Déploiement

### Docker (auto-hébergé)

```bash
docker compose up -d

# L'app écoute sur 127.0.0.1:5002
# Configurer un reverse proxy (nginx, Caddy) pour l'exposer
```

### Scalingo

L'application tourne sur Scalingo dans un seul conteneur web.

```bash
# Créer l'application
scalingo create matometa

# Ajouter PostgreSQL
scalingo addons-add postgresql postgresql-starter-512

# Variables obligatoires
scalingo env-set AGENT_BACKEND=cli
scalingo env-set CLAUDE_CODE_OAUTH_TOKEN=xxx
scalingo env-set ADMIN_USERS=user@example.com
scalingo env-set AUTOMETA_ENV=prod   # matometa ; sur autometa-staging : =staging

# Sources de données (selon config/sources.yaml)
scalingo env-set MATOMO_API_KEY=xxx
scalingo env-set METABASE_STATS_API_KEY=xxx
scalingo env-set METABASE_DATALAKE_API_KEY=xxx

# Stockage S3 (recommandé — le filesystem Scalingo est éphémère)
scalingo env-set S3_BUCKET=matometa
scalingo env-set S3_ENDPOINT=https://s3.fr-par.scw.cloud
scalingo env-set S3_ACCESS_KEY=xxx
scalingo env-set S3_SECRET_KEY=xxx

# Connexion par Inclusion Connect (Authentik), derrière oauth2-proxy
scalingo env-set OAUTH2_PROXY_PROVIDER=oidc
scalingo env-set OAUTH2_PROXY_OIDC_ISSUER_URL=https://connect.inclusion.gouv.fr/application/o/<app>/
scalingo env-set OAUTH2_PROXY_CLIENT_ID=xxx
scalingo env-set OAUTH2_PROXY_CLIENT_SECRET=xxx
# ... voir .env.example pour la liste complète

# Déployer
git push scalingo main
```

**Variables automatiques Scalingo :**
- `DATABASE_URL` : fournie par l'addon PostgreSQL
- `PORT` : port d'écoute (utilisé par oauth2-proxy)

**Fichiers de configuration :**
- `Procfile` : uvicorn derrière oauth2-proxy
- `.buildpacks` : apt (bibliothèques de l'`Aptfile`) + Python + oauth2-proxy
- `bin/post_compile` : installe le CLI Claude Code, le Chromium de `verify_dashboard` et `merman-cli` (graphiques des cartes Slack)
- `.python-version` : version Python
- `pyproject.toml` / `uv.lock` : dépendances (uv)

#### Staging

App Scalingo parallèle `autometa-staging`, addon PostgreSQL dédié.

**Flux de déploiement** :

| Workflow | Trigger | Cible |
|---|---|---|
| `deploy-staging.yml` | `push` sur `main` | `autometa-staging` |
| `deploy-prod.yml` | `push` d'un tag semver `vX.Y.Z` | `matometa` (prod) |

Les deux délèguent la mécanique au workflow réutilisable `_deploy.yml`. Pour shipper en prod : tagger un commit déjà déployé en staging (`git tag v1.2.3 && git push origin v1.2.3`).

**Authentification CI** : secret repo `SCALINGO_SSH_KEY` (clé privée). La clé publique correspondante doit être déclarée sur chaque app via `scalingo --app <name> keys-add`.

### Review apps

Une pull request interne non-draft **portant le label `review-app`** obtient une review app
Scalingo, créée par la CI une fois lint, sécurité, tests et migrations au vert. Sans le label, rien
n'est créé. L'URL apparaît dans l'encart de déploiement de la PR.

| Événement | Ce qui se passe |
|---|---|
| Label `review-app` posé sur une PR ouverte non-draft | la CI crée la review app, attend ses addons, puis la déploie |
| Nouveau commit sur une PR labellisée | la CI redéploie, sans rien demander à personne |
| Label `review-app` retiré, ou PR repassée en draft | la CI éteint l'app (`web` à zéro conteneur). L'addon PostgreSQL, lui, continue de tourner |
| 72 h sans déploiement | Scalingo détruit l'app et son addon. Le push suivant la recrée |
| PR fermée ou fusionnée | Scalingo détruit l'app sans délai. La CI éteint l'encart de la PR |

La CI **ne peut pas supprimer** une review app : le compte qu'elle utilise est collaborateur de
`autometa-staging`, et Scalingo réserve la suppression au propriétaire. Les trois destructions
ci-dessus viennent donc toutes de Scalingo lui-même, via `delete_on_close_enabled` et
`delete_stale_enabled`. Si l'un de ces deux réglages est désactivé depuis le dashboard, des review
apps resteraient en vie sans que rien ne les rattrape : la CI vérifie le premier à chaque exécution
et échoue s'il a bougé.

Une review app est un enfant de `autometa-staging` : elle **hérite de ses variables
d'environnement**, donc de vraies clés Matomo, Metabase, S3 et du token Anthropic. Elle reçoit en
revanche ses **propres addons**, vides : aucune donnée de staging n'est copiée, et le catalogue
Matomo ou Metabase reste vide.

Le postdeploy joue les migrations, puis pose un **jeu de démonstration** inventé
(`fixtures/review/`) : cinq conversations (une très longue, une d'administrateur, une conversation
et son clone, une signalée) et six tableaux de bord (sans cron, avec cron et historique
d'exécutions, publié en staging, en requête live sur `autometa_tables_db`, avec persistance dans
`dashboard_storage`, archivé). L'administrateur est fictif, `admin.demo@example.org`, ajouté à
`ADMIN_USERS` sur les seules review apps. Chaque déploiement purge le jeu puis le recrée : ce qu'on
y a modifié disparaît. Un échec ne bloque pas le déploiement : il part dans Sentry. Pour le
retirer :

```bash
scalingo --app autometa-staging-pr<N> run python -m lib.review_fixtures --purge
```

Le prochain déploiement le repose. Les tags restent.

Les fichiers des tableaux de bord vont dans le bucket S3 de staging, et la publication dans le
bucket public de staging. `DASHBOARD_STORAGE_DB_URL` est lui aussi hérité : la table de notes du
tableau à persistance vit dans la base de staging. Toutes les review apps partagent ces copies :
la dernière déployée impose sa version des fichiers de `fixtures/review/`, staging les voit aussi,
et la purge les laisse en place. Les `data.json` sont écrits au seed par le
`cron.py` de démonstration, puis chaque nuit par `cron.json`, que la review app exécute comme
staging, sans appel réseau.

Le job attend la fin du build avant de publier l'URL, donc elle répond dès qu'elle apparaît dans
la PR — au prix de deux à trois minutes de CI en plus. En contrepartie, une review app qui ne
démarre pas fait échouer la CI au lieu d'afficher une coche verte sur un lien mort.

C'est la raison pour laquelle les pull requests venant de forks n'en obtiennent pas, et n'en
obtiendront pas : cf. le bulletin Scalingo SSB-2023-001. Pour prévisualiser une contribution
externe, pousser la branche dans le dépôt et ouvrir une PR interne.

Conception et décisions : `docs/plans/2026-08-11-review-apps-ci-design.md`.

## Développement

```bash
make dev        # Serveur local (lance autometa)
make test       # Suite unit hermétique (aucun service requis)
make test-cov   # unit + integration + couverture fusionnée (Postgres + Redis requis)
make e2e        # Parcours de navigateur Playwright (exige `make dev` en parallèle)
make hooks      # Installe le hook git pre-commit (lint + suite unit)
make lint       # Vérification ruff
make format     # Auto-format
make migrate    # Appliquer les migrations Alembic
make ci         # lint + security + migrations + test-cov + diff-cover
```

Les tests se répartissent en trois couloirs (cf. `.claude/rules/tests.md`) : non marqué = unit hermétique,
`integration`/`e2e` = besoin de Postgres + Redis, `external` = vrais services externes, lancé à la main uniquement.

### Commandes installées

| Commande | Description |
|----------|-------------|
| `autometa` | Lance le serveur web |
| `sync-sites` | Synchronise les baselines Matomo → PostgreSQL + warmup |
| `sync-inventory` | Synchronise l'inventaire Metabase → PostgreSQL + warmup |

### Backend Ollama (local, sans clé API)

```bash
# Démarrer Ollama (Docker ou natif)
docker compose --profile ollama up -d
# ou: ollama serve

# Lancer l'app avec le backend Ollama
AGENT_BACKEND=cli-ollama make dev
```

Variables Ollama configurables dans `.env` : `OLLAMA_BASE_URL`, `OLLAMA_REMOTE_BASE_URL`,
`OLLAMA_API_KEY`, `OLLAMA_MODEL`, `OLLAMA_SMALL_MODEL`, `OLLAMA_REQUEST_TIMEOUT`. La cible effective est l'instance locale
tant qu'`OLLAMA_API_KEY` est vide, et Ollama Cloud dès qu'elle est renseignée.

### Backend Mistral (preuve de concept)

`AGENT_BACKEND=cli-mistral` et `MISTRAL_API_KEY` font tourner l'agent sur Mistral 5 Flash. Mistral n'a pas d'API
compatible Anthropic : l'application traduit elle-même les échanges du CLI, dans son propre processus. Les
conversations partent alors chez un tiers. Limites connues : ni PDF, ni recherche web ; `usage_events`
n'a que les tokens de sortie, le log `agent.mistral.usage` a tout.

### Moteur de secours

`AGENT_FALLBACK_BACKEND=cli-ollama` fait continuer les conversations sur Ollama quand la limite d'usage
Claude est atteinte, jusqu'à l'heure de reprise annoncée. Si le secours épuise à son tour son quota,
l'utilisateur reçoit un message de limite globale. Vide, la fonctionnalité est éteinte. Le secours reçoit le même
prompt système que Claude, adresse e-mail de l'utilisateur courant comprise.

Simuler une coupure (pour tester la bascule en staging) ou en lever une (faux positif) :

```bash
python -m web.engine_limits simulate cli --seconds 600   # ou : redis-cli SET autometa:limit:cli 1 EX 600
python -m web.engine_limits clear cli                    # ou : redis-cli DEL autometa:limit:cli autometa:usage:cli
```

### Usage de Claude

Avec `AGENT_BACKEND=cli`, l'application suit la part consommée des fenêtres de 5 heures et de la semaine du compte Claude.
La semaine ne compte que si elle se remplit plus vite que le temps ne passe.

| Part d'une fenêtre | Effet |
|---|---|
| 70 % | L'audit des conversations et le rattrapage des tags attendent |
| 85 % | De plus, les nouvelles conversations démarrent sur Sonnet et le gardent ; un avis le dit dans le fil |
| Limite atteinte | Le moteur de secours, s'il y en a un |

Après un changement de compte Claude, `python -m web.engine_limits clear cli` oublie le relevé de l'ancien.

### Evals

Comparer les réponses entre backends (Claude vs Ollama) :

```bash
docker compose --profile ollama up -d
.venv/bin/python evals/run_eval.py
```

Les résultats sont stockés dans `evals/` (gitignored).

## Licence

Projet interne de la PDI (Plateforme de l'inclusion).
