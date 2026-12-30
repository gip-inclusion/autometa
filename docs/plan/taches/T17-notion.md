# T17 · TDB Notion

## But
Prouver qu'un TDB peut lire une API externe à l'affichage : la source Notion dans le moteur, puis la carte par département du TDB Notion, sans `cron.py`.

## Contexte
- `HORS/notion/` : `cron.py`, `app.js`, `index.html`, `style.css`, `departements.geojson`, et `data.json` pour comparer. Ce dernier ne va ni dans le dépôt ni dans un rapport.
- `HORS/recherche/existant.md` : sections 2.11, 2.13 et 2.15, constats X12 et X17, choix CH7 et CH24. `HORS/recherche/prerequis-et-risques.md` : essai P6.
- Design : `tdb-decisions.md`, codes Q10 (appel direct, cache par délai, dernière bonne réponse) et Q11 ; `tdb-design.md`, M4.
- Code repris : `lib/notion.py` (`notion_request`, `query_rows`, `query_database`, `extract_page_properties`).
- Posé avant : manifeste (T01), L1 (T03), moteur et cache (T04, T06), gabarit (T05), API et lecteur (T07).

## Périmètre
**1. Source, `web/tdb/notion_source.py`**
- Une requête `notion` déclare un alias de base et la liste de ses propriétés (`base` et `properties`, posés par T01, ne pas les redéfinir).
- Identifiants des bases en configuration : `TDB_NOTION_BASES`, posé par T01. Alias : `pipe` et `relances`. L'enregistrement (`register.py` et `go_live`) refuse un alias inconnu ou une requête sans propriété, avec un test. Aucun identifiant dans `tdb/`, les tests ou le rapport.
- La réponse suit l'API du README et ne contient que les propriétés déclarées.
- Lecture bornée à 25 s, pagination et reprises comprises : ajouter à `lib/notion.py` des paramètres facultatifs de délai et de nombre d'essais. Les valeurs par défaut et les appelants actuels ne changent pas.
- Cache : la clé ne contient aucune version de table, la réponse est fraîche 1 minute (D24), puis conservée 24 h comme dernière bonne réponse. Une seule lecture à la fois par requête, par le verrou de T06.
- Panne ou délai dépassé, toute erreur HTTP de Notion comprise (401, 404, 429) : servir la dernière bonne réponse, avec son `read_at` d'origine et `cached: true`. Sans réponse gardée : 503 et un message français. Une erreur n'est jamais mise en cache.
- Les plafonds du README valent aussi pour cette source.

**2. TDB, `tdb/pipe-rdv-insertion/`** (D8)
- Deux requêtes Notion : les bases `PIPE_DB` et `RELANCES_DB` de `cron.py`, avec les seules propriétés lues par la carte et son panneau de détail.
- Une requête sur l'entrepôt, agrégée par département et type d'organisation : participations de 2026, honorées sur les 90 jours avant la dernière donnée, premier et dernier rendez-vous honoré. Dates de 2026 écrites en dur, comme aujourd'hui.
- Front : carte, légende, choix du mode, panneau de détail. Le rapprochement des deux bases par nom de département se fait dans la page.
- Fond de carte et bibliothèques copiés dans le dossier du TDB (CH7). Heure de lecture affichée pour chaque source (CH24).
- Retirés (D25) : tables, onglets, bilan, échanges, organisations actives, et les deux catégories de carte qui dépendent des échanges. La liste est écrite dans la page « Méthode » du TDB et dans le rapport.
- `embeddable` faux, pas d'`export` : ce TDB reste interne.

- Décisions : D14, D15, D24, D25. Hors périmètre : bases des comptes rendus et des actions, écriture dans Notion, autres API, contrôle par `last_edited_time` (hors POC) ; mesures sur l'app de test (T19).
- Repli : avant d'écrire le front, lancer l'essai P6 sur l'app de test, en n'affichant que le code HTTP de chaque base. Si une base répond autre chose que 200, finir avec des réponses Notion inventées, noter « À faire par Clément : partager la base avec l'intégration de staging », et laisser T19 noter la preuve réelle « non prouvé ». App absente ou `P6` impossible : même repli.

## Vérification
```bash
make lint && make test
uv run --frozen pytest -m "integration or not integration" tests/test_tdb_notion_source.py tests/test_notion.py tests/test_tdb_manifest.py
E2E_BASE_URL=http://127.0.0.1:<port> uv run --frozen pytest -m browser browser/test_tdb_notion.py
```
Lancer aussi la commande L1 donnée par le rapport de T03 sur le nouveau dossier.
- Cas de la source, avec Notion simulé : deux pages de résultats, 429, panne avec puis sans réponse gardée, délai total dépassé, expiration après 1 minute sans attente réelle.
- `browser/test_tdb_notion.py` se saute si la cible n'a pas `TDB_ENABLED`.
- Le navigateur affiche la carte avec des réponses inventées (`page.route`), un clic remplit le panneau, et une source en panne laisse l'autre visible.
- Preuve négative 1 : retirer le filtre des propriétés, le test qui cherche une propriété non déclarée dans la réponse devient rouge ; le remettre.
- Preuve négative 2 : mettre une erreur en cache, le test de panne devient rouge ; rétablir.
- `git grep -nE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}|[0-9a-f]{32}' -- 'tdb/**' tests/test_tdb_notion_source.py` ne trouve aucun identifiant réel.

## Fini quand
- Les deux parties ont chacune leur commit, la source d'abord.
- `find tdb -name cron.py` ne rend rien.
- L1 accepte la requête sur l'entrepôt et le registre la marque comme lecture d'un `raw*`.
- Le rapport donne les codes HTTP de P6, et les écarts voulus avec l'ancien TDB.
