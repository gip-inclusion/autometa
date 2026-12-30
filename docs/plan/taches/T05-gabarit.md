# T05 · Gabarit à lecture en direct

## But
Donner à l'agent le gabarit actuel, branché sur le moteur au lieu de `data.json`. T09, T10, T12 et T17 partent de lui.

## Contexte
- Le gabarit reste celui d'aujourd'hui : HTML, CSS et JavaScript simples. Ni React, ni compilation, ni paquet npm (D2).
- Source : `docs/dashboard-template/` (`index.html`, `app.js`, `components.js`, `style.css`). Elle ne change pas : elle sert aux TDB actuels.
- `HORS/recherche/existant.md` : section 2.3, X12, CH7, CH10, CH24. Biome ne couvre pas ces dossiers.
- T01 fournit `tdb/demo/` sans front. T07 sert les pages, en parallèle : les deux tâches s'appuient sur la balise de configuration décrite ici.

## Périmètre
- `docs/dashboard-template-live/` : `index.html`, `app.js`, `components.js` et `style.css` repris du gabarit actuel, `vendor/chart.umd.js` (copie de `browser/fixtures/chart.umd.js`), `tdb.js`, `tdb.json`, `sql/`. Aucune ressource externe, sauf la balise Matomo existante. Manifeste et SQL : slug `dashboard-template-live`, mêmes tables synthétiques que `demo`.
- Police : copier les `.woff2` de `HORS/lourd/fonts/` dans `vendor/fonts/`, adapter les `@font-face` de `style.css`, retirer les `.woff` et la graisse sans fichier (Medium italique). La CSP de T07 bloquerait les adresses actuelles.
- Balise de configuration, écrite telle quelle dans `index.html`, avant les scripts : `<script type="application/json" id="tdb-config">{}</script>`. Le lecteur (T07), l'intégré (T16) et l'export (T15) remplacent `{}` par `{"slug": "…", "version": "<sha>", "mode": "live"}` ou `"mode": "files"`.
- `tdb.js`, client commun, seul fichier qui appelle le réseau :
  - `tdb.query(nom, filtres)` rend les lignes en objets, `readAt` et `cached` ;
  - `tdb.options(filtre)` rend les valeurs d'un filtre `code`, par la liste ou la requête du manifeste (colonnes `value` et `label`), lu dans `tdb.json` ;
  - mode `live` : `POST /api/tdb/<slug>/q/<requête>`, corps du contrat d'API ;
  - mode `files` : lit `data/<requête>.json`, ou `data/<requête>/<valeur>.json` quand la requête utilise le filtre d'`export`. Sans valeur choisie : `data/<requête>/_all.json`. Même JSON que l'API. Une valeur donnée à un autre filtre est une erreur visible ;
  - configuration vide ou mode inconnu : erreur visible, aucun appel.
- `app.js` : `mountFilters` est gardé. Un changement de filtre relance les requêtes qui l'utilisent. Les autres filtres restent dans la page.
- Une réponse arrivée après un choix plus récent est ignorée.
- États : « Chargement… » pendant l'attente, « Aucune donnée pour ces filtres », erreur avec le message français de l'API et un bouton « Réessayer ». Sur 409 : « Une nouvelle version est disponible » et un bouton qui recharge la page.
- Pied de page : « Lu dans l'entrepôt le … », tiré de la plus ancienne `read_at` affichée. En mode `files` : même texte.
- Toute donnée passe par `textContent`.
- `tdb/demo/` : front copié du gabarit et adapté à ses deux requêtes.
- `tests/test_live_template.py` : le manifeste du gabarit est valide, et chaque `tdb/*/tdb.js` est identique à celui du gabarit.
- `docs/interactive-dashboards.md` : section « TDB lus en direct », 30 lignes au plus.
- Hors périmètre : route et CSP (T07), jeton d'un intégré (T16), production des fichiers de l'export (T15), `verify_dashboard` et consignes de l'agent (T14), saisie en cours vue par le panneau du chat (T12).

## Vérification
```bash
make lint
make test
uv run --frozen pytest tests/test_live_template.py tests/test_knowledge_consistency.py
make browsers
uv run --frozen pytest browser/test_live_template.py -m browser
```
- `browser/test_live_template.py` suit `browser/test_dashboard_template.py` : copie du gabarit, serveur local, réponses de l'API simulées par `page.route`. Aucune application n'est nécessaire. Il couvre les deux modes, chaque état, le changement de filtre et la réponse en retard. Il ouvre aussi `tdb/demo`.
- Si `lib/tdb_sql.py` est déjà dans `poc/tdb`, le lancer sur le gabarit et sur `demo`.
- Preuve négative 1 : une valeur contenant du HTML s'affiche en texte. Passer par `innerHTML`, le test devient rouge ; revenir.
- Preuve négative 2 : modifier `tdb/demo/tdb.js`, le test d'identité devient rouge ; restaurer.

## Fini quand
- Le contrôle visuel `lib.dashboard_quality.judge` ne rend aucune erreur sur le gabarit et sur `tdb/demo`, données simulées.
- Le corps envoyé ne contient que `filters` et `version`, vérifié par un test.
- `git diff --stat origin/poc/tdb -- docs/dashboard-template/` est vide.
- Une capture du gabarit et une de `tdb/demo`, dans `docs/plan/constats/T05-*.png`, ont été relues, et le rapport dit ce qu'elles montrent. Repli : Chromium impossible à installer, le noter et laisser la preuve au job « Parcours de navigateur ».
