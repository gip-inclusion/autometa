# T00 · Préalable

Hors DAG. À finir avant le lancement. Commandes détaillées : `HORS/recherche/prerequis-et-risques.md`, section 5 (codes A et B).

## Par Clément

| Code | Geste | Moment |
|---|---|---|
| C1 | Créer le jeton classique, `public_repo` seul, 30 jours, et le ranger dans `~/.config/autometa-poc/github-token` (A1) | Avant la PR |
| C2 | Partager les 2 bases Notion avec l'intégration de staging (A6) | Avant la PR |
| C3 | Autoriser les sessions à modifier `.github/**` et `Makefile`, et à pousser `tache/*` et `poc/tdb` : modifier à la main `.claude/settings.json`, `gates.toml` (A3) et `.claude/rules/code.md` (exception de push, D4). Ce commit n'ira jamais dans `main` | Quand la branche existe |
| C4 | Prévenir Yannick et l'équipe : PR à ne pas fusionner, label à garder (A8) | Avant la PR |
| C5 | Se connecter une fois sur l'app de test, dans la fenêtre ouverte par la commande (B2) | Quand l'app répond |
| C6 | Laisser le Mac branché et allumé, Docker lancé (B3) | Au lancement |

## Par Claude, après accord sur le plan

| Code | Geste |
|---|---|
| P1 | Lancer S0 et reporter le résultat dans la fiche T10 |
| P2 | Commit du plan, création et poussée de `poc/tdb`, PR vers `main` avec le label `review-app` (D5) |
| P3 | Créer l'environnement GitHub `tdb-poc` et y poser `TDB_BUNDLE_SECRET` (A4). Écrire `~/.config/autometa-poc/app.env`, liste ci-dessous |
| P4 | Poser les variables de l'app de test (B1), puis vérifier que `CONTAINER_VERSION` y est et vaut le sha déployé |
| P5 | Jouer les essais P1 à P7 des prérequis, puis lancer l'orchestratrice |

`app.env`, une variable par ligne, JSON sans espace (la commande B1 coupe aux espaces) :

| Variable | Valeur |
|---|---|
| `SESSION_SECRET`, `TDB_BUNDLE_SECRET`, `TDB_REGISTRY_KEY` | aléatoires, 32 octets en hexadécimal |
| `TDB_ENABLED` | `true` |
| `TDB_BASE_BRANCH` | `poc/tdb` |
| `TDB_NOTION_BASES` | `{"pipe":"<id>","relances":"<id>"}`, identifiants de `PIPE_DB` et `RELANCES_DB` dans `HORS/notion/cron.py` |
| `TDB_EMBED_KEYS` | `{"essai":{"key":"<aléatoire>","tdb":["essai-s3"],"origins":["http://127.0.0.1:8765"]}}` |

`TDB_GITHUB_TOKEN` n'y est pas : l'orchestratrice le pose après la preuve de T02.

## Fini quand
- Aucune ligne `à valider` ne reste dans `decisions.md`.
- C1 à C5 sont faits, C6 est prêt.
- `HORS/s0/s0-*.json` existe, ou Clément a accepté son absence.
- P1 à P7 des prérequis sont verts, sauf P7 si le jeton manque : le chantier part alors avec le repli de T02.
