# T19 · Constat S3

## But
Dire, mesures à l'appui, si les trois diffusions fonctionnent sur l'app de test : publié, intégré, source Notion. Cette tâche constate, elle ne corrige rien.

## Contexte
- Preuves attendues : `docs/plans/tdb-poc.md`, section 6, tableau S3.
- `HORS/recherche/existant.md` : constat X10, choix CH6, CH21 à CH23. `HORS/recherche/prerequis-et-risques.md` : « CDN de staging », essais P5 et P6, moment B.
- Rapports de T09, T15, T16 et T17 : slugs, commande de la page de test, alias Notion.
- App : `gh pr list --head poc/tdb --base main --json number,url` donne le numéro N, l'app s'appelle `autometa-staging-prN`. Session connectée : `~/.config/autometa-poc/session.json`. Clés : `~/.config/autometa-poc/app.env`. Jamais affichés.
- Les fusions et les variables de l'app reviennent à l'orchestratrice (D5, D6).

## Périmètre
- Créer `docs/plan/constats/s3.md` et `docs/plan/constats/mesures_s3.py`, qui reçoit l'adresse de l'app et le chemin de la session en arguments.
- Vérifier d'abord que l'app sert le dernier commit de `poc/tdb`, un écart limité à `tdb/` et `docs/plan/` étant admis, et noter ce sha en tête du constat.
- Une ligne par preuve :

| Preuve | Expérience | Réussi si |
|---|---|---|
| D9, T5, D7a | Publier le simple, ouvrir chaque région et la France entière sur le lien public | Tous les filtres marchent, mêmes chiffres que l'interne le même jour, aucun appel à l'app |
| P2 | Sur `essai-s3`, publié d'abord : retirer la colonne `types` de l'interne par une PR de test, fusionner | Empreintes des fichiers publiés identiques avant et après la fusion, le publié change seulement après republication |
| D4b | Dépublier, puis republier | Ancienne adresse absente après 60 s, nouvelle adresse servie |
| T6, V3, D7c | Page de test locale, deux périmètres, jeton expiré, jeton sans périmètre | Sorties disjointes et non vides, 403 pour les deux derniers |
| M4 | TDB Notion : 3 ouvertures à froid, 3 en cache, puis API coupée | Latences mesurées, dernière bonne réponse servie pendant la coupure |

- Chaque ligne du constat : `réussi`, `échoué` ou `non prouvé`, la mesure, la commande exacte, le sha, la date.
- D4b : le vidage du CDN a sa propre ligne, `non prouvé`. Raison : staging ne garde rien en cache (`x-cache: skipped`). Relever cet en-tête deux fois.
- P2 : retirer `types` du SQL, du front et de son test, depuis `tache/T19-p2`, PR par `gh pr create --base poc/tdb`. Une seconde PR remet la colonne à la fin. Si la première n'est pas fusionnée, garder les preuves locales de T15 et noter « non prouvé sur l'app ».
- T6 : TDB `essai-s3`, application `essai`, page hôte sur le port 8765, origine déjà posée par T00. Un appel HTTP envoie `Origin: <adresse de l'app>` et vérifie le code d'erreur du corps : `web/origin.py` rend aussi des 403.
- M4 : à froid, attendre l'expiration du cache (1 minute). API coupée : demander un identifiant faux pour l'alias `pipe` dans `TDB_NOTION_BASES`, mesurer après expiration, demander la remise de la vraie valeur, puis vérifier que la lecture directe revient. Si T17 a noté une base non partagée : ligne « non prouvé », avec l'action de Clément.
- Comparer la carte Notion à l'ancien TDB par des comptes par catégorie. `HORS/notion/data.json` sert de référence datée : expliquer les écarts dus au temps passé. Aucun nom de personne ni commentaire Notion dans le constat.
- Demande à l'orchestratrice (fusion, variable, redémarrage) : écrire `DEMANDE ORCHESTRATRICE : <geste précis>` comme dernière ligne à l'écran, puis vérifier l'effet chaque minute, 60 minutes au plus. Sans effet à ce terme, la preuve est « non prouvé » et la suite continue.
- Effacements et dépôts : seulement sous `dashboards/poc-tdb/`, par les fonctions de l'app.
- Repli : app indisponible plus de 60 minutes, jouer la preuve en local avec `tdb/demo`, noter « réussi en local, non prouvé sur l'app ».
- Jeton GitHub absent de l'app (verdict négatif de T02) : jouer brouillon, PR et fusion en local avec `tests/fake_github.py`, noter « réussi en local, non prouvé sur l'app », continuer les autres preuves.
- Décisions : D14, D15, D16, D19, D22, D24. Hors périmètre : corriger le code (l'orchestratrice relance la tâche fautive), constats S1 et S2 (T11, T18), bénéfices et relecture générale (T20).

## Vérification
```bash
uv run --frozen ruff check docs/plan/constats && uv run --frozen ruff format --check docs/plan/constats
uv run --frozen python docs/plan/constats/mesures_s3.py --help
/usr/bin/grep -cE '\| (réussi|échoué|non prouvé)' docs/plan/constats/s3.md
```
- La troisième commande rend 6 ou plus.
- Preuve négative 1 : le contrôle « aucun appel à l'app » est lancé sur la page interne du simple. Il doit trouver des appels, sinon il ne prouve rien.
- Preuve négative 2 : le contrôle « sorties disjointes » est lancé avec deux fois le même périmètre. Il doit échouer.
- `gitleaks detect --log-opts=origin/poc/tdb..HEAD` ne signale rien. Commande absente de la machine : le noter, la CI de la PR le lance.

## Fini quand
- `docs/plan/constats/s3.md` a une ligne remplie pour chacune des 5 preuves et pour le CDN, sans case vide.
- Les variables changées pour les mesures ont repris leur valeur, vérifié par le comportement de l'app et sans afficher leur contenu.
- Le simple et `essai-s3` sont publiés, à jour de l'interne, et leurs liens sont dans le constat.
- Le constat ne contient ni secret, ni jeton signé, ni identifiant Notion, ni donnée personnelle.
- Le rapport liste les échecs et la tâche qui devrait les corriger.
