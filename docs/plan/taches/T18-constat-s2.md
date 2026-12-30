# T18 · Constat S2

## But
Dire, mesures à l'appui, si la fabrication d'un TDB fonctionne sur l'app de test : du brouillon créé dans le chat à la version interne. Cette tâche constate, elle ne corrige rien.

## Contexte
- Preuves attendues : `docs/plans/tdb-poc.md`, section 6, tableau S2.
- `HORS/recherche/existant.md` : constat X4, choix CH3, CH14, CH15 et CH16. `HORS/recherche/prerequis-et-risques.md` : moment B, sections 6 et 7.
- Rapports de T02, T08, T12, T13 et T14, et constat de T11.
- App : `gh pr list --head poc/tdb --base main --json number,url` donne le numéro N, l'app s'appelle `autometa-staging-prN`. Session connectée : `~/.config/autometa-poc/session.json`, chargée par Playwright, jamais affichée.
- Les fusions et les variables de l'app reviennent à l'orchestratrice (D5, D6).

## Périmètre
- Créer `docs/plan/constats/s2.md` et `docs/plan/constats/mesures_s2.py`. Le script reçoit l'adresse de l'app et le chemin de la session en arguments. Reprendre les fonctions du script de T11 s'il existe.
- Vérifier d'abord que l'app sert le dernier commit de `poc/tdb`, un écart limité à `tdb/` et `docs/plan/` étant admis (T13 ne redéploie pas dans ce cas), et noter ce sha en tête du constat.
- Depuis le chat, créer un TDB au slug `essai-s2`, avec une requête agrégée sur une table `public` du TDB simple.
- Une ligne par preuve :

| Preuve | Expérience | Réussi si |
|---|---|---|
| Agent (reste de S1) | Demander `essai-s2` dans le chat | L1 l'accepte, sans correction hors du chat |
| D4 | Une modification, puis le retour arrière | L'interne ne change pas, le brouillon reprend l'état précédent |
| D4c | Deuxième conversation sur le même TDB | Bloquée, avec le lien de la PR en cours |
| D2, D4d, D10 | Fusion de la PR | Nouvelle version servie sans autre geste, délai mesuré |
| D4b, D4e | Deuxième fusion | Une seule version interne, registre à jour, ancienne version en 409 |
| D2b, V15 | Appel extérieur, appel à un autre TDB | Refusés par la CSP hors du panneau, accès à la page parente refusé par L1, panneau utilisable (CH3) |
| D7b, D11 | Parcours complet | PR ouvertes par l'app : `headRefName` commence par `tdb/essai-s2-` et le numéro est celui de `tdb_drafts` (l'auteur GitHub est le même que celui de l'orchestratrice) ; contrôle de T02 rejoué, l'agent ne trouve ni le jeton ni les `TDB_*` |

- Chaque ligne du constat : `réussi`, `échoué` ou `non prouvé`, la mesure, la commande exacte, le sha, la date. Un critère changé par une décision est cité avec son code.
- Ajouter la limite connue de D10 en deux phrases, avec renvoi à X4 et CH3, sans mode opératoire. Pour D7b, écrire seulement « présent » ou « absent », jamais une valeur.
- Demande à l'orchestratrice : écrire `DEMANDE ORCHESTRATRICE : fusionner la PR #n` comme dernière ligne à l'écran, puis interroger `gh pr view n --json state` chaque minute, 60 minutes au plus. Sans fusion à ce terme, la preuve est « non prouvé » et la suite continue.
- Un échec est noté avec sa cause probable, puis la preuve suivante est jouée. Un échec sur le jeton ou l'isolation est écrit en tête du constat et du rapport.
- Repli : app indisponible plus de 60 minutes, jouer la preuve en local avec `AGENT_BACKEND=fake` et `tdb/demo`, noter « réussi en local, non prouvé sur l'app ».
- Jeton GitHub absent de l'app (verdict négatif de T02) : jouer brouillon, PR et fusion en local avec `tests/fake_github.py`, noter « réussi en local, non prouvé sur l'app », continuer les autres preuves.
- Lecture par une autre personne (D9) : une seule personne est connectée sur l'app de test. La jouer en local avec `tests/oidc_provider.py`, et l'écrire.
- Décisions : D6, D7, D9, D10. Hors périmètre : corriger le code (l'orchestratrice relance la tâche fautive), publication, intégré et Notion (T19), bénéfices et relecture générale (T20), suppression de `essai-s2` (liste de T20).

## Vérification
```bash
uv run --frozen ruff check docs/plan/constats && uv run --frozen ruff format --check docs/plan/constats
uv run --frozen python docs/plan/constats/mesures_s2.py --help
/usr/bin/grep -cE '\| (réussi|échoué|non prouvé)' docs/plan/constats/s2.md
gh pr list --base poc/tdb --state all --json number,state,headRefName,author
```
- La troisième commande rend 7 ou plus.
- Preuve négative : lancer le contrôle D2b sur une page de test locale sans CSP. Il doit signaler que l'appel passe, sinon le contrôle ne prouve rien. Le résultat est dans le constat.
- `gitleaks detect --log-opts=origin/poc/tdb..HEAD` ne signale rien. Commande absente de la machine : le noter, la CI de la PR le lance.

## Fini quand
- `docs/plan/constats/s2.md` a une ligne remplie pour chacune des 7 preuves, sans case vide.
- Chaque `réussi` a une mesure ou une sortie de commande dans le constat.
- Le constat ne contient ni secret, ni adresse email, ni donnée personnelle.
- Le rapport liste les échecs et la tâche qui devrait les corriger.
