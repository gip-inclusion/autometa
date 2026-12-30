# T09 · TDB simple

## But
Le TDB `tdb-cidff` lit l'entrepôt à l'affichage, sans `cron.py`, avec les mêmes écrans et les mêmes chiffres. Il sert ensuite aux mesures (T11) et à la publication (T15).

## Contexte
- Source : `HORS/simple/` (`cron.py`, `app.js`, `index.html`, `style.css`, `data.json` du 30/12). `territoire()` dans `cron.py` donne chaque calcul à reproduire.
- SQL déjà réécrit pour une région : `SQL_SIMPLE` dans `HORS/s0/s0.py`.
- `HORS/recherche/existant.md`, sections 2.13 à 2.15, choix CH7, CH9, CH10, CH18.
- Noms exacts de la commande L1, du moteur et des fonctions de `tdb.js` : rapports de T03, T04, T05 et T07.
- Aucun accès à l'entrepôt ici. Les chiffres réels sont comparés par T11, sur l'app de test.

## Périmètre
- `tdb/tdb-cidff/` : `tdb.json`, `sql/`, `index.html`, `app.js`, `style.css`, `components.js`, `vendor/`, et `tdb.js` recopié sans changement.
- Un filtre `region`, type `code`, valeurs rendues par la requête `regions` : `FR` et les codes Insee de `REGIONS`. Une région absente de cette table garde le code calculé par `cron.py`.
- Douze requêtes, agrégées en SQL : `regions`, `structures`, `suivi` (organisation, état, délai, refus automatique), `suivi_siae` (3 employeurs par organisation), `types_siae`, `top_siae` (5 employeurs et nombre total), `annees`, `motifs` (8), `candidats`, `orientations` (organisation, année, statut), `orientations_structures` (5), `comparaison` (une ligne par région et une pour la France, avec les colonnes de l'accueil et de l'onglet Comparaison).
- `orientations.services`, calculé par `cron.py` mais jamais affiché, n'est pas repris : écart voulu.
- Le début des orientations et les bornes de la fenêtre sont des colonnes de `regions`.
- Dates : `current_date` devient `cast(:today as date)`. Fenêtre de 12 mois finie au premier jour du mois, comme dans `cron.py`.
- Le rattachement d'une orientation (`DISTINCT ON`) se fait avant le filtre région. À égalité dans un classement, tri par libellé puis identifiant.
- `app.js` : changer de région envoie le filtre au serveur, avec états chargement et erreur du gabarit. Recherche, tri, département et activité restent dans la page. La variable `top` est renommée, L1 la refuse. Onglets, carte, FAQ, `?region=` et `?onglet=` gardés.
- Leaflet 1.9.4 et le logo sont copiés dans `tdb/tdb-cidff/vendor/`. Les tuiles OpenStreetMap et Matomo restent externes (CH7). Bloqués par la CSP de T07 : le reste de la page marche, écart noté. Téléchargement impossible : logo remplacé par son texte, Leaflet pris par `npm pack leaflet@1.9.4`, sinon carte masquée et écart noté.
- `export` : le filtre `region`. `embeddable` faux.
- `scripts/tdb_compare_cidff.py` : exécute le `cron.py` d'origine donné par `--origin` dans un dossier temporaire, joue les requêtes du TDB par le moteur pour chaque région, compare tous les indicateurs. Sortie : nombre de valeurs comparées, écarts, écarts dus à une égalité. Code 1 s'il reste un écart inexpliqué. `--sql-dir` permet d'essayer un autre dossier SQL : il passe L1 puis `engine.execute`, et n'écrit rien en base.
- Décisions : D2, D8, D13, D14. Hors périmètre : mesures réelles (T11), publication (T15), moteur et gabarit (T04, T05, T07 : un défaut se note, il ne se contourne pas).
- `lib/tdb_sql.py` peut aussi être modifié par T10 : une fonction ajoutée des deux côtés se garde une fois.

## Vérification
```bash
make lint && make test
uv run --frozen pytest -m integration tests/test_tdb_cidff.py
uv run --frozen python -m tests.tdb_cidff_data
PYTHONPATH=. uv run --frozen python scripts/tdb_compare_cidff.py --origin <HORS>/simple/cron.py
/usr/bin/grep -rnE 'current_date|now\(\)|data\.json' -i tdb/tdb-cidff --include='*.sql' --include='app.js'
```
- `tests/tdb_cidff_data.py` crée les trois tables de l'entrepôt avec des lignes inventées, chargées par le test et, avant le script, en ligne de commande. Le test n'ouvre jamais `HORS`, absent en CI : ses valeurs attendues sont écrites à la main. Lignes : deux régions, une organisation sans région, une orientation rattachable à deux organisations, une égalité.
- Le script de comparaison tourne sur ces mêmes lignes, dans la base de test. Le `grep` ne rend rien.
- L1 accepte les douze requêtes.
- Preuve négative 1 : fausser une condition d'une requête, le script rend le code 1 ; la remettre.
- Preuve négative 2 : une région inconnue, un filtre non déclaré et un corps contenant `sql` sont refusés en 400.
- App servie en local : les sept onglets s'affichent pour `FR` et une région, sans erreur dans la console, hors refus CSP de Matomo. Captures dans `data/tdb-verif/` (hors git).

## Fini quand
- `tdb/tdb-cidff/` n'a ni `cron.py` ni `data.json`, et la comparaison locale rend zéro écart inexpliqué.
- Aucune réponse ne dépasse 5 000 lignes pour `FR` avec 100 organisations inventées.
- Le rapport donne la commande que T11 lancera sur l'app de test, et liste les écarts voulus.
