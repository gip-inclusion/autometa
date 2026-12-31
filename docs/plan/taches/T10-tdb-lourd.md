# T10 · TDB lourd

## But
Le TDB `suivi-salaries-iae-territoires` affiche en direct, pour une zone d'emploi, ses compteurs par mois et sa liste de contrats. Il montre si un cas lourd tient sans table préparée.

## Contexte
- SQL à reprendre : `LIGNES`, `SQL_COMPTEURS` et `SQL_LISTE` dans `HORS/s0/s0.py`. Lecture du résultat : `docs/plan/recherche/s0.md`.
- Résultat de S0 : le plus récent `HORS/s0/s0-*.json` (`b.total_s`, `b.mesures`, `c`, `zone.code`). Il peut manquer.
- Écrans : `HORS/lourd/index.html`, `app.js`, `style.css`. **Ne pas ouvrir `HORS/lourd/data/`** : données personnelles.
- `HORS/recherche/existant.md`, sections 2.13 à 2.15, choix CH7, CH17, CH18. Noms exacts des outils : rapports de T03, T04, T05 et T07.
- Aucun accès à l'entrepôt ici : durées et chiffres réels sont mesurés par T11.

## Périmètre
- `tdb/suivi-salaries-iae-territoires/` : fichiers du contrat commun. Un filtre `zone`, type `code`, liste d'une seule valeur : `1109` (Paris), la zone mesurée en S0.
- Deux requêtes, car S0 compte 15 857 contrats pour cette zone, au-delà des 5 000 lignes permises : `compteurs` (par mois, classe et nature) et `contrats`, avec un filtre `mois` (type `date`, premier jour du mois). Sans `mois` : mois en cours. Jamais de liste coupée en silence. La page les lance en parallèle. Les classes `exclue` et `a_classer` n'existent que dans les compteurs, sans motif : il peut toucher à la santé ou à la justice.
- `CURRENT_DATE` devient `cast(:today as date)`. Les tableaux `:codes` et `:zones` sont remplacés par `public.dim_commune` (`type_commune = 'COM'`), comme le fait `correspondance()`, avec une ligne par code (`DISTINCT ON`) et un code sur 5 caractères. Les fonctions Python `cinq`, `parente` et `dep` sont écrites en SQL.
- Page : graphique et tableau par mois, onglets par classe, liste par structure, filtres situation, structure et type dans la page. Retirés : carte, contacts, noms, liens de dossier, PASS, bilans, totaux nationaux, export CSV, avis Tally, Matomo.
- `embeddable` faux, pas d'`export` : ce TDB n'est ni publié ni intégré.
- `scripts/tdb_compare_salaries.py` : importe `s0.py` par son chemin (`--s0`), remplace `s0.LOURD` par le dossier donné en `--lourd`, réutilise `verite`, `compteurs_sql` et `comparer`, et compare au SQL du TDB joué par le moteur. N'affiche que des nombres : compteurs différents, lignes d'un seul côté, égalités. Aucun identifiant. Référence des communes : `dim_commune` par défaut, `zones-emploi.json` avec `--communes`. `--sql-dir` essaie un autre dossier SQL : il passe L1 puis `engine.execute`, et n'écrit rien en base. Dans un conteneur, `s0.py` attend l'arborescence `/tmp/poc/data/tdb-poc/{s0,lourd}/` : la donner dans le rapport.
- La variable `top` de `app.js` est renommée, L1 la refuse. `lib/tdb_sql.py` peut aussi être modifié par T09 : garder les deux côtés.
- **Résultat de S0 (30/12, zone `1109`)** : mêmes chiffres, aucun compteur différent, 20 contrats différents sur 15 856, tous à égalité dans les données. Durées : environ 12 s par requête, 18 s au premier passage, 30 s si les deux se suivent. Le calcul lit 8 Go, car les tables de contrats n'ont pas d'index utile.
- Mêmes chiffres = aucun écart hors `dont_egalite_dans_les_donnees`.
- Livrer dans tous les cas, T11 mesure l'ouverture réelle. Réduire d'abord le SQL : ne calculer dans `contrats` que ce qui sert au mois demandé, dans `compteurs` que ce qui se compte.
- Écrire dans le rapport une section « Demande à la data », prête à envoyer : modèle `reporting` pré-agrégé (grain, colonnes, fréquence), index sur `contrat_id_structure` déclaré dans le modèle dbt, raison chiffrée. Au-delà de 25 s, la page affiche le message de l'erreur 504.
- Décisions : D8, D13, D14. Hors périmètre : mesures (T11), envoi de la demande (Clément), changement de plafond (contrat commun).

## Vérification
```bash
make lint && make test
uv run --frozen pytest -m integration tests/test_tdb_salaries.py
uv run --frozen python -m tests.tdb_salaries_data
PYTHONPATH=. uv run --frozen python scripts/tdb_compare_salaries.py --s0 <HORS>/s0/s0.py --lourd <HORS>/lourd
/usr/bin/grep -rniE 'current_date|now\(\)|presc_|acc_nom|courriel|telephone' tdb/suivi-salaries-iae-territoires --include='*.sql' --include='app.js' --include='index.html'
git diff --name-only origin/poc/tdb... | /usr/bin/grep -E 'data/|\.csv$'
```
- `tests/tdb_salaries_data.py` crée les tables lues avec des lignes inventées, pour le test et pour le script. `HORS/s0/verif_locale.py` contient déjà le DDL et des lignes factices. Un cas par classe : `negative`, `positive`, `suite`, `sans_pass`, `fin_pass`, `sans_saisie`, `embauche` (4 natures), `exclue`, `a_classer`, et un contrat hors zone.
- Les valeurs attendues sont écrites à la main dans le test, qui n'ouvre jamais `HORS`. `scripts/tdb_compare_salaries.py` tourne aussi sur ces lignes et rend zéro écart. Les deux `grep` ne rendent rien.
- L1 accepte les deux requêtes.
- Preuve négative 1 : une autre zone est refusée en 400 ; élargir la liste, le test devient rouge ; la remettre.
- Preuve négative 2 : ajouter le motif aux lignes `exclue`, un test devient rouge ; le retirer.
- App servie en local, données inventées : compteurs, onglets et liste s'affichent sans erreur dans la console.

## Fini quand
- Les classes et compteurs attendus sont tous rendus sur les lignes inventées.
- Le rapport donne la commande de comparaison pour T11.
- La demande à la data est écrite.
- Aucune donnée tirée de l'entrepôt n'est dans le dépôt, un journal ou une capture.
