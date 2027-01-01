# Architecture

## Vue d'ensemble

FastAPI multi-workers. Les tours d'agent (une question et toute sa réponse) vivent dans PostgreSQL : la table `turns` dit quel tour joue, sur quel worker et au nom de qui, et chaque worker uvicorn y prend les tours prêts à jouer. Redis ne porte que des signaux : les notifications SSE passent par Redis pub/sub, donc n'importe quel worker peut servir n'importe quel flux. Un tour part tant que la mémoire du conteneur, avec celle que les agents en cours peuvent encore prendre, est sous 70 % de sa limite, jusqu'à `MAX_CONCURRENT_AGENTS` tours par worker ; les autres attendent et partent d'eux-mêmes.

## Couches

**`web/`** — Application FastAPI, routes, templates Jinja2, SSE, TaskRunner (`web/runner.py`), backends agent (`web/agents/`). Dépend de `lib/`.

**`lib/`** — Clients API Matomo et Metabase, interface de requête unifiée, observabilité. Ne connaît pas FastAPI.

**`skills/`** — Capacités agent. Chaque skill a un `SKILL.md` et un `scripts/`.

**`knowledge/`** — Base de connaissances markdown, structurée par domaine.

**`config/`** — Configuration des sources de données (`sources.yaml`, substitution `${env.VAR}`).

## Flux principaux

**Conversation** : POST message → le magasin ouvre un tour (un seul ouvert par conversation) et y écrit la question → `runner.submit()` lui donne sa demande → un worker prend le tour dans la base → spawn agent CLI (stream-json) → parse events → persist en DB → publication pub/sub → SSE → navigateur. À la fin, le runner clôt le tour dans le magasin (`close_turn`), qui décide de la suite : libérer la conversation, ou ouvrir le tour des messages en attente. Arrêter clôt le tour dans le magasin, et un signal Redis le reprend aussitôt au worker qui le joue (à défaut, son battement suivant) ; un tour clos ne peut plus rien clore. Un tour dont le worker ne donne plus signe de vie est rendu par le balayage des autres. Un tour qui finit sans réponse laisse dans le fil une note qui dit pourquoi ; s'il a échoué sans qu'on l'ait arrêté, la page propose de reposer la question. Le marqueur de fin de tour (clé `done`) et les signaux vers les pages passent par Redis ; les perdre ne perd aucun tour.

**Connexion** : Inclusion Connect (Authentik), par OIDC. Selon `AUTH_MODE`, c'est oauth2-proxy, devant l'application, qui connecte (`proxy`, par défaut) ou l'application elle-même (`app`). Le code lit l'identité au même endroit dans les deux cas, `web/identity.py`. Voir `docs/authentification.md`.

**Rendu d'une conversation** : le serveur produit le HTML, la page ne transforme plus de Markdown. `lib/answer_html.py` convertit le Markdown d'une réponse et le nettoie ; `web/conversation_html.py` assemble les blocs de la page (questions, réponses, cartes de rapport, appels d'outils). Le même rendu sert à l'ouverture de la page et pendant un tour, où le flux SSE envoie des blocs HTML prêts à poser. Ce qui reste au navigateur : dessiner les graphiques Mermaid et brancher les comportements.

**Requête API** : Agent exécute Python → `lib.query.execute_*_query()` → client API avec retry → signal d'observabilité sur stdout → TaskRunner parse → DB.

**Lecture d'un ticket Zendesk** : `lib/zendesk.py` reçoit la réponse → `lib/zendesk_privacy.py` en tire les textes, sauf pour les chemins connus sans usagers → `lib/masking/` les masque → le lecteur ne reçoit que des étiquettes (`lib/masking/labels.py`). Le modèle qui repère les noms tient dans un seul processus par conteneur, lancé par le premier lecteur, joint par une socket Unix, arrêté après dix minutes sans demande ou, si la mémoire manque, avant tout agent. Il répond morceau par morceau : un long ticket ne retient pas les autres. Conversations, crons et conteneurs ponctuels passent par le même chemin. Sans modèle ou en cas de panne, aucun texte de ticket ne sort ; la page `/sources` en donne la cause et le canal d'alerte est prévenu une fois. Le but est qu'un LLM extérieur (Claude ou un autre) ne reçoive pas ce qui identifie facilement un usager ; les utilisateurs internes, eux, ont le droit de lire les tickets. Masquer trop est donc sans gravité, et les initiales restent : « Mme V. [USAGER 1] ». Cela protège d'une fuite par inadvertance, pas d'un agent décidé : il tourne sous le même compte que l'agent, qui a aussi les identifiants de Zendesk. Il n'est pas complet : `tests/test_masking.py` fige ce qu'il laisse passer. La table `support_emplois_tickets_infos` n'est pas couverte.

**Modèle de masquage** : dans le bucket S3 (`models/`), son empreinte dans `lib/masking/files.py`. À déposer dans le bucket de **staging** (que lisent aussi les review apps), puis dans celui de **production**, **avant** de livrer un code qui change l'empreinte : sans lui, tous les tickets sont retenus dès le déploiement. `scripts/build_masking_model.py` l'entraîne en quelques minutes sur des tickets inventés, puis `--publish` le dépose dans le bucket configuré. En local, seule la lecture des tickets en dépend ; il va dans `data/models/`. L'empreinte ne se retrouve que depuis le commit nommé dans `lib/masking/files.py`, sur un Mac Apple Silicon ; sinon, copier les deux fichiers depuis le bucket de staging.

## Déploiement

| Environnement | DB | File/SSE | Stockage |
|---|---|---|---|
| Local (docker-compose) | PostgreSQL | Redis | S3 (RustFS) |
| Scalingo | PostgreSQL addon | Redis addon | S3 (Scaleway) |

PostgreSQL et Redis sont requis dans tous les environnements (`DATABASE_URL`, `REDIS_URL`).
