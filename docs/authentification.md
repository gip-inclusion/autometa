# Authentification

Deux modes, choisis par la variable `AUTH_MODE`, lue au même endroit par le script de démarrage
(`bin/with_review_app_auth.sh`) et par l'application (`web/config.py`).

| | `proxy` (par défaut) | `app` |
|---|---|---|
| Qui connecte | oauth2-proxy, devant l'application | l'application, par OIDC |
| Identité d'une requête | l'en-tête `X-Forwarded-Email` posé par le proxy | la session ouverte à la connexion |
| Requête sans identité | l'utilisateur par défaut (`DEFAULT_USER`) | refusée : une page part vers la connexion, le reste reçoit un 401 |
| En-têtes d'identité reçus | lus | ignorés |
| Port écouté par l'application | 8080, derrière le proxy | celui du routeur (`PORT`) |
| Se déconnecter | par le proxy (`/oauth2/sign_out`) | lien « Se déconnecter » de la barre latérale |

Dans les deux modes, le fournisseur d'identité est Inclusion Connect (`connect.inclusion.gouv.fr`), une
instance d'Authentik.

Toute lecture d'identité passe par `web/identity.py`.

## Mode `app`

- **Porte fermée par défaut.** Chaque route nomme une ligne de la table d'accès (`web/access.py`, voir
  `docs/utilisateurs.md`) ; toutes exigent une session, sauf celles dont la ligne dit « tout le monde » : les
  routes de connexion (`/login`, `/oauth2/callback`, `/logout`) et le contrôle préalable CORS de `/api/query`
  (`OPTIONS`, que le navigateur envoie sans cookie ; la requête elle-même exige la session). Les montages
  (`/static`, `/common`) demandent la session eux aussi. `tests/test_login.py` parcourt toutes les routes de
  l'application réelle et échoue quand une route ouverte à tous apparaît sans y être inscrite.
- **Connexion.** Authlib : découverte, `state`, `nonce`, PKCE S256, vérification de la signature, de
  `iss`, `aud` et de l'expiration du jeton d'identité. L'adresse de retour est lue dans la
  configuration, jamais déduite de la requête.
- **Règle d'entrée.** Le fournisseur d'identité décide : qui il connecte entre, quel que soit le
  domaine de son adresse. L'application refuse seulement une adresse qu'il dit non vérifiée, ou mal
  formée. Elle n'applique aucune règle de domaine à la connexion (Slack garde la sienne, voir § Slack) :
  la restriction qu'oauth2-proxy appliquait (`OAUTH2_PROXY_EMAIL_DOMAINS`) n'existe plus en mode
  `app`, et entre exactement qui le fournisseur d'identité connecte. Une session ouverte vaut jusqu'à son expiration.
- **Session.** Cookie signé, `HttpOnly`, `SameSite=Lax` ; sur un serveur, `Secure` et préfixe
  `__Host-`. Un jour à compter de la connexion, sans prolongation, puis retour par le fournisseur
  d'identité, qui reconnecte sans rien demander la personne qu'il connaît encore. Le cookie n'est pas révocable un par un : changer `SESSION_SECRET` ferme toutes les
  sessions.
- **Nom.** Le nom du jeton d'identité est écrit dans `users` à la connexion (`web.users.seen`).
- **Déconnexion.** Elle ferme la session d'Autometa, pas celle du fournisseur d'identité.

## Écritures : la garde d'origine

Dans les deux modes, une requête `POST`, `PUT`, `PATCH` ou `DELETE` n'est admise que si elle vient
d'une page de l'application (`web/origin.py`, un middleware : il couvre toutes les routes, les
montages et les adresses sans route). Le cookie de session, comme celui du proxy, part aussi avec
une requête écrite par un autre site du même domaine : `SameSite=Lax` ne l'arrête pas.

| La requête porte | Décision |
|---|---|
| `Sec-Fetch-Site: same-origin` | admise |
| `Sec-Fetch-Site` d'une autre valeur (`same-site`, `cross-site`, `none`) | refusée, 403 |
| pas de `Sec-Fetch-Site`, un `Origin` égal à `Host` | admise |
| pas de `Sec-Fetch-Site`, un autre `Origin` | refusée, 403 |
| ni l'un ni l'autre, ni `Cookie` ni `Authorization` (un appelant hors navigateur) | admise |
| ni l'un ni l'autre, avec `Cookie` ou `Authorization` | refusée, 403 |

Seule exception : `POST /api/query` accepte aussi un `Origin` de `CORS_ALLOWED_ORIGINS`. La garde est
le seul contrôle d'origine de cette route : un appel d'une page de l'application y passe même quand
l'adresse de l'application n'est pas dans la liste (review app, poste local), et la route ne lit la
liste que pour poser les en-têtes CORS de sa réponse. Un script qui
appelle l'application avec un cookie ou un `Authorization` envoie `Origin` (l'adresse de
l'application). Dans les tests, tout `TestClient` parle comme une page de l'application
(`tests/conftest.py`) ; un test de contrefaçon écrit ses propres en-têtes.

## Variables

Le mode `app` reprend les réglages d'oauth2-proxy sous leurs noms : passer d'un mode à l'autre ne
demande pas de les recopier.

| Variable | Rôle |
|---|---|
| `AUTH_MODE` | `proxy` ou `app`. Toute autre valeur arrête le démarrage. |
| `SESSION_SECRET` | Signe le cookie de session. Exigé en mode `app`, 32 caractères au moins, propre à l'application. |
| `SESSION_SECONDS` | Durée d'une session ; un jour par défaut. |
| `OAUTH2_PROXY_OIDC_ISSUER_URL` | Émetteur OIDC. |
| `OAUTH2_PROXY_CLIENT_ID`, `OAUTH2_PROXY_CLIENT_SECRET` | Client OIDC. |
| `OAUTH2_PROXY_REDIRECT_URL` | Adresse de retour, `…/oauth2/callback` dans les deux modes. |
| `OAUTH2_PROXY_EMAIL_DOMAINS` | Lue par oauth2-proxy seul, en mode `proxy`. L'application ne la lit dans aucun mode. |
| `ADMIN_USERS` | Admins. Sans cette variable, `admin@localhost` n'est admin que sur un poste local. |
| `CORS_ALLOWED_ORIGINS` | Origines qui lisent et écrivent sur `/api/query` avec la session du visiteur. Sans cette variable : `https://matometa.osc-fr1.scalingo.io` et `https://autometa.inclusion.gouv.fr` partout, plus `http://localhost:5000` et `http://127.0.0.1:5000` sur un poste local seulement. Posée, elle remplace cette liste en entier, quel que soit l'environnement. |

En mode `app`, l'application refuse de démarrer sans émetteur, client, adresse de retour ou secret
de session.

## Slack

Une demande venue de Slack est admise quand la personne est membre à part entière de l'espace Slack
de l'application (ni invitée, ni bot, ni compte désactivé) et que son adresse est en
`inclusion.gouv.fr`, ce domaine exactement, sans ses sous-domaines. Contrairement à la connexion, Slack
garde une règle de domaine, dans les deux modes : un espace Slack peut compter des membres à part
entière d'autres organisations. Avoir déjà une conversation dans Autometa n'ouvre rien à qui ne remplit
pas ces conditions.

## Passer d'un mode à l'autre

La connexion n'a aucune règle de domaine : avant la première bascule, vérifier dans Authentik ce qui en
tient lieu, la liaison de politique de l'application, l'inscription, des adresses uniques et non
modifiables et la revendication `email_verified`. Depuis Slack, la règle de domaine (§ Slack) s'ajoute
à l'exigence de connexion par SSO de l'espace, à vérifier elle aussi.

Aucun déploiement : une variable et un redémarrage.

```bash
scalingo --app <app> env-set SESSION_SECRET="$(openssl rand -base64 48)"   # une fois, avant la première bascule
scalingo --app <app> env-set AUTH_MODE=app
scalingo --app <app> restart
```

Retour arrière :

```bash
scalingo --app <app> env-set AUTH_MODE=proxy
scalingo --app <app> restart
```

Au retour en mode `proxy`, les sessions d'Autometa ne donnent plus aucune identité ; chacun repasse
par le proxy.

## En local

Sans `AUTH_MODE`, rien ne change : pas de proxy, pas de connexion, l'utilisateur par défaut.

Pour essayer la connexion, `tests/oidc_provider.py` est un fournisseur d'identité jetable (découverte,
clés, formulaire, échange du code avec PKCE). Il n'est pas Authentik et ne sert qu'aux tests et aux
essais locaux :

```bash
uv run python -m tests.oidc_provider --port 8794 --issuer http://127.0.0.1:8794 \
  --client-id autometa-local --client-secret <secret> \
  --redirect-uri http://127.0.0.1:8000/oauth2/callback \
  --account 'prenom.nom@inclusion.gouv.fr:<mot de passe>:Prénom Nom'

AUTH_MODE=app SESSION_SECRET=<32 caractères au moins> \
  OAUTH2_PROXY_OIDC_ISSUER_URL=http://127.0.0.1:8794 OAUTH2_PROXY_CLIENT_ID=autometa-local \
  OAUTH2_PROXY_CLIENT_SECRET=<secret> OAUTH2_PROXY_REDIRECT_URL=http://127.0.0.1:8000/oauth2/callback \
  make dev
```

Les parcours de navigateur s'y connectent une fois pour toute la suite quand `E2E_LOGIN`
(`adresse:mot de passe`) est posée ; `browser/test_login.py` joue alors la connexion, le refus d'une
adresse que le fournisseur dit non vérifiée (`E2E_REFUSED_LOGIN`), la déconnexion et la fin de
session (`E2E_SESSION_SECONDS`, avec un serveur lancé sous le même `SESSION_SECONDS`).

## Dans les tests

Un seul point d'entrée pour « connecté en tant que » : `tests.identity.signed_in_as(adresse)` rend
les en-têtes d'une requête faite par cette personne, dans le mode en cours. Un test n'écrit ni
l'en-tête du proxy ni le cookie de session à la main.
