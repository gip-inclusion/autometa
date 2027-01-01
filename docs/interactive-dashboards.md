# Tableaux de bord

Règles pour créer des tableaux de bord (TDB) frontend dans `/data/interactive/`.

« Tableau de bord » est le terme canonique. « Dashboard » est un synonyme acceptable. « Application interactive » est l'ancien nom — à ne plus utiliser.

Les TDB sont privés par défaut (accessibles aux utilisateurs d'Autometa). Certains peuvent, optionnellement, être rendus publics (cf. spec V1).

## Modèle de données

L'inventaire des TDB vit dans la table `dashboards` en base. C'est la **source de vérité** : un TDB n'apparaît dans la liste, la sidebar, la home, que s'il a une ligne en DB. Le dossier `data/interactive/{slug}/` reste l'endroit où vit le **code** du TDB ; il est synchronisé vers S3 par `web/sync_to_s3.py`.

Flags portés par la ligne `dashboards` :

- `is_archived` — un TDB archivé est invisible des listes par défaut.
- `has_cron` — `cron.py` du TDB doit être exécuté périodiquement.
- `has_api_access` — appelle `/api/query` en live (rend le TDB **non publiable**).
- `has_persistence` — lit ou écrit via `dashboard_storage` (idem, **non publiable**).

## Création et modification : passer par les skills

Pour créer un nouveau TDB ou modifier un TDB existant, **toujours** utiliser les skills dédiés. Pas d'écriture directe sur `data/interactive/` ni d'INSERT manuel en DB côté agent.

### `create_dashboard` (création)

Invoquer dès que l'utilisateur demande un nouveau TDB. Le skill génère le scaffold de `data/interactive/{slug}/`, insère la ligne `dashboards` + tags, et retourne le chemin créé.

```bash
python skills/create_dashboard/scripts/create_dashboard.py \
    --slug mon-tdb \
    --title "Mon tableau de bord" \
    --description "Description courte" \
    --website emplois \
    --tags trafic,candidats \
    --has-cron
```

### `update_dashboard` (modification)

**Point d'entrée canonique** dès qu'un utilisateur exprime le souhait de modifier un TDB existant. Garantit que c'est le bon slug, met à jour la DB, et retourne l'`originating_user_email` (parfois différent) et le chemin des conventions à respecter pour la suite.

```bash
python skills/update_dashboard/scripts/update_dashboard.py \
    --slug mon-tdb \
    --title "Nouveau titre" \
    --add-tags trafic --remove-tags ancien-tag \
    --has-api-access true
```

Les deux skills lisent `AUTOMETA_CONVERSATION_ID` et `AUTOMETA_USER_EMAIL` injectés automatiquement dans l'environnement par le runtime agent.

### `verify_dashboard` (vérification avant partage)

Une fois les fichiers du TDB écrits, le skill l'affiche dans un navigateur sans écran et rend un
verdict réussi / échoué : erreurs JavaScript, fichiers non chargés, graphiques vides ou manquants,
valeurs cassées à l'écran, mise en page qui déborde. L'agent corrige jusqu'au verdict réussi — trois
tentatives au plus — et, à défaut, donne le lien en listant les problèmes restants. Détail :
`skills/verify_dashboard/SKILL.md`.

Le navigateur s'installe avec `make browsers` en local ; sur Scalingo (prod, staging, review apps),
`bin/post_compile` l'installe au build, avec ses bibliothèques système déclarées dans l'`Aptfile` ;
il est aussi inclus dans l'image Docker.

## Stack

- **Vanilla JS** — pas de React, Vue ou autre framework.
- **HTML sémantique** — utiliser les bons éléments (`<nav>`, `<main>`, `<article>`, `<table>`…).
- **CSS** — custom properties, dépendances minimales. Pas de Tailwind.
- **Graphiques** — D3.js ou Observable Plot pour les visualisations complexes, Chart.js pour les plus simples.
- **Scripts externes** — uniquement depuis jsDelivr `/npm/`, unpkg, d3js.org ou le dossier du TDB. Le navigateur refuse tout autre domaine (consigne de sécurité CSP envoyée avec chaque page), et le TDB casse. Pour une bibliothèque absente de ces sites, copier son fichier dans le dossier du TDB. L'écriture d'une page ou d'un `.js` qui charge un script d'ailleurs, par `<script src>` ou par un import ES, est refusée. Une URL construite à l'exécution échappe à ce contrôle : seul le rapport CSP la signale, une fois la page ouverte.

## Structure de fichiers

Chaque dashboard vit dans son propre dossier :

```
data/interactive/
└── mon-dashboard/
    ├── index.html          # Point d'entrée
    ├── style.css           # Styles
    ├── components.js       # Composants du gabarit (filtres, chiffres clés, graphiques, tableau)
    ├── app.js              # Logique applicative
    ├── data.json           # Données statiques (si besoin)
    └── cron.py             # Script de rafraîchissement des données (voir ci-dessous)
```

Ne pas créer de HTML auto-suffisant (CSS et JS inline dans `index.html`) : ce n'est pas découvrable. La structure ci-dessus **doit** être respectée : CSS et JS vivent dans leurs fichiers.

## Point de départ : copier le template

Tout nouveau dashboard part du gabarit dans `docs/dashboard-template/` :

```bash
cp -r docs/dashboard-template data/interactive/mon-dashboard
```

Le template fournit :
- `index.html` — un plan de page possible : titre, filtres, chiffres clés, un graphique principal et un secondaire, tableau de détail, date de fraîcheur
- `style.css` — police Marianne, palette, styles des composants, du mobile et de l'impression
- `components.js` — des composants prêts à reprendre ou à adapter (voir « Composants du gabarit »)
- `app.js` — un exemple complet, des visites par mois et par appareil, à adapter
- `cron.py` — la requête de cet exemple, à remplacer par des appels de `lib.dashboard_api`

Ensuite : écrire la logique dans `app.js`, remplir (si besoin) `cron.py`.

Le gabarit est un point de départ, pas une forme imposée : garder ce qui sert la question posée, retirer ou remplacer le reste. Ce qui est exigé, c'est le résultat (voir « Choisir et lire un graphique »).

Si le dashboard n'utilise pas de données pré-calculées (requêtes live via `/api/query` uniquement, ou dashboard qui n'a pas besoin d'être rafraîchi), supprimer `cron.py` et mettre à jour `has_cron` et `has_api_access` via `update_dashboard`.

## Métadonnées : source de vérité DB

Les métadonnées d'un TDB (titre, description, tags, flags, cadence cron) vivent dans la table `dashboards`. C'est la source de vérité. Un TDB n'apparaît dans la liste que s'il a une ligne en DB — la présence du dossier `data/interactive/{slug}/` ne suffit pas.

Les métadonnées se définissent via les skills `create_dashboard` et `update_dashboard`, ou depuis l'éditeur de la page de détail du TDB.

Champs cron portés par la ligne `dashboards` :
- `cron_schedule` — crontab définissant la cadence (ex. `0 6 * * *`). Positionné via `--cron-schedule` : jetons `daily`/`weekly`/`monthly` ou leur crontab équivalent uniquement (le dispatcher 06h ne gère que ces trois cadences).
- `cron_timeout` — timeout d'un run en secondes. Positionné via `--cron-timeout`.
- `cron_enabled` — active ou désactive le cron. Togglable depuis l'UI `/cron`.

`web/cron.py` lit ces trois champs depuis la DB — pas depuis un fichier.

> **APP.md en cours de retrait.** Des fichiers `APP.md` peuvent encore exister sur S3 (fichiers legacy). Ils ne sont plus écrits ni lus pour les métadonnées. Leur suppression est une étape humaine ultérieure.

## Accès aux données

### Pied de page « dernière mise à jour »

Toujours afficher la date de fraîcheur des données en pied de page. Avec `cron.py`, lire `metadata.generated_at` depuis `data.json` (voir ci-dessous). Sans cron, écrire une date en dur correspondant à la dernière régénération manuelle.

```html
<footer>
    <p>Données mises à jour le <span id="generated-at">…</span></p>
</footer>
```

```javascript
const data = await fetch('data.json').then(r => r.json());
const generatedAt = data.metadata?.generated_at;
if (generatedAt) {
    document.getElementById('generated-at').textContent = generatedAt;
}
```

### Mode par défaut : `cron.py` → `data.json`

Sauf cas particulier, la donnée doit être pré-calculée et vivre dans `data.json`. Le frontend lit simplement le fichier :

```javascript
async function loadData() {
    const response = await fetch('data.json');
    return response.json();
}
```

Un script `cron.py` dans le dossier du dashboard refresh `data.json` automatiquement. Ce mode est le seul qui permet de rendre public le dashboard (pas de session authentifiée requise).

#### Installation

```
data/interactive/mon-dashboard/
├── index.html
├── ...
├── cron.py      ← script de rafraîchissement
└── data.json    ← écrit par cron.py
```

Le script tourne comme un processus Python standard avec `PYTHONPATH` pointé sur la racine du projet. Il importe `lib.dashboard_api` — et rien d'autre du dépôt — pour interroger Matomo, Metabase, data·inclusion, autometa_tables_db, Datadog, `dashboard_storage` et la base applicative Mon Récap. Son working directory est le dossier du dashboard, donc `open('data.json', 'w')` écrit au bon endroit.

**Un `cron.py` ne tourne que si le TDB est enregistré** avec `has_cron` : le système de cron découvre les tâches via la table `dashboards`, pas en scannant les dossiers. Un dossier non enregistré n'est jamais exécuté.

**Le cron ne voit que son propre dossier.** En production il tourne isolé dans un répertoire temporaire ; les autres dashboards n'existent pas à côté de lui. Un chemin `../autre-dashboard/…` ou `/app/data/interactive/autre/…` ne résout rien. Si le cron a besoin de données produites par un autre dashboard, il les régénère depuis la source primaire (Matomo, Metabase, GitHub…) plutôt que de lire son `data.json`. Régénérer les mêmes données dans deux dashboards est acceptable ; les coupler via un fichier ne l'est pas.

En production, `data.json` est synchronisé vers S3 — les fichiers écrits par `cron.py` survivent aux redéploiements.

#### La façade `lib.dashboard_api`

Un dashboard n'importe qu'un seul module du dépôt : `lib.dashboard_api`. Tout le reste — `lib.query`,
`web.db`, `web.config` — est interne et n'a jamais promis d'être stable ; un dashboard qui s'y branche
casse au premier refactor, souvent sans crasher : il continue de tourner et produit des chiffres faux.

La façade expose `query_matomo`, `query_metabase`, `query_data_inclusion`, `query_autometa_tables`,
`query_datadog`, `count_datadog`, `sample_datadog`, `query_airtable`, `query_github`, `read_github_file`,
`search_github_code`, `query_notion`,
`query_tally`, `query_attio`, `query_brevo`, `search_zendesk_tickets`, `count_zendesk_views`, `zendesk_view_ticket_dates`, `list_dashboards`, `query_storage` et
`query_appli_monrecap`. Toutes renvoient un `QueryResult` (`success`, `data`, `error`, `execution_time_ms`) et
ne lèvent jamais. Le `caller` est fixé par la façade : inutile de le passer.

Trois fonctions couvrent Datadog. `query_datadog(search, days=7, group_by=None, compute=None,
window=None)` agrège les logs ; `count_datadog(search, days=7, distinct=None, window=None)` renvoie un
`data` valant `{"count": n, "distinct": m}` (`distinct` à `None` sans facette) ; `sample_datadog(service,
search="", days=7, limit=100, window=None)` renvoie jusqu'à `limit` événements bruts du service `service`, du
plus récent au plus ancien.
Par défaut la fenêtre est glissante, `now-Nd → now`, refusée au-delà de 30 jours de rétention ; deux
exécutions à des heures différentes ne comptent donc pas les mêmes événements. `window=("2026-08-01",
"2026-09-01")` fixe des bornes absolues, transmises telles quelles à l'API et **non vérifiées** : une borne
antérieure à la rétention renvoie un total tronqué sans erreur. Un `str` dans `group_by` devient une facette
triée par volume décroissant (50 valeurs) ; le helper `by_count(facette, limite)`, lui aussi exporté par la
façade, produit la même chose avec une autre limite ; un `dict` est transmis tel quel. `data` de
`query_datadog` est la liste brute des buckets Datadog : `[{"by": {facette: valeur}, "computes": {"c0": n,
"c1": m}}]`, `c0`/`c1` suivant l'ordre de `compute`.

Les logs portent des données personnelles (URL, identifiants d'utilisateurs, en-têtes), et un TDB peut publier ce
qu'il lit. Les événements de `sample_datadog` sont des logs bruts : l'échantillon est restreint à un seul service,
nommé exactement (sans joker ni opérateur), et `search` ne peut qu'affiner dans ce service ; `limit` est plafonné à
10 000. Hors de ces bornes, le résultat est en échec sans appel à Datadog. Un `group_by` renvoie lui aussi des
valeurs brutes : grouper par `@usr.id`, `@usr.email` ou `@http.url` liste les identifiants et les URL eux-mêmes.
Ne jamais publier tels quels, dans un `data.json` public, des événements ni des valeurs de facette qui désignent
une personne.

Elle expose aussi `list_variants()` : les déclinaisons déclarées du tableau de bord dont le cron
tourne (clé, libellé, jeton, chemin `data/<jeton>.json`), lues en base d'après
`AUTOMETA_DASHBOARD_SLUG`, posé par le runner de cron. Pour un lancement à la main, passer le slug :
`list_variants("mon-tdb")`. Voir § Mode multi-sources.

`query_airtable(base_id, table, view=None, fields=None, formula=None)` lit les enregistrements d'une table ou
d'une vue Airtable (pagination complète) ; `data` est la liste brute des enregistrements `{id, createdTime,
fields}`. Ils portent des données personnelles (emails, téléphones) : ne publier que les champs nécessaires.

GitHub, Notion, Tally et Zendesk sont en **lecture seule**. GitHub se limite aux dépôts **publics** de `gip-inclusion`,
`betagouv`, `numerique-gouv` et `suitenumerique` : le jeton de l'application pourrait voir des dépôts privés, et un TDB peut publier ce
qu'il lit. `query_github(path, params=None)` fait un GET sur l'API REST (`path` en `repos/<org>/<dépôt>/…`, `data` =
le JSON brut). `read_github_file(repo, path, ref=None)` renvoie le texte d'un fichier (`repo` en `org/dépôt`).
`search_github_code(repo, pattern, ref=None, glob=None, ignore_case=False, max_results=200)` cherche une expression
régulière étendue dans tout le dépôt, par un clone jetable plutôt que par l'API de recherche : `data` vaut `{commit,
total, matches: [{path, line, text}]}`. Chaque appel refait le clone (quelques secondes) : un motif qui couvre tout
le besoin plutôt qu'une boucle d'appels. `query_notion(database_id,
filter=None, sorts=None)` lit toutes les pages d'une base, filtre et tri au format de l'API Notion.
`query_tally(form_id, filter=None)` renvoie `{questions, submissions}` d'un formulaire.
`query_brevo(instance, method, params=None)` lit un compte Brevo de `config/sources.yaml` (`marketing`, `emplois`,
`dora`), en lecture seule et sans contacts : `templates` (`with_content`), `campaigns` (`status`, `with_content`),
et `sends_by_template` (`days` ≤ 90) qui compte les envois par modèle sans rendre d'adresse : une ligne
par modèle (`templateId`, `count`, `lastDate`, l'objet se lit par `templates`), une ligne par objet pour les emails
sans modèle vus au moins cinq fois, et une ligne sans objet, avec `subjects`, pour les autres. Le contenu HTML
(`with_content`), les noms, les objets et les aperçus sortent avec leurs adresses masquées. Une méthode ou un paramètre hors de cette liste échoue sans appel
à Brevo, avec la liste de ce qui est permis.
`query_attio(method, params=None)` lit le CRM Attio en lecture seule : `objects`, `attributes` (`object`), `options`
(`object`, `attribute`), `records` (`object`, `filter`, `fields`, `limit` ≤ 500), `count` (`object`, `filter`, `by`)
qui rend `{total, complete, by_<attribut>}` (`complete` vaut `false` au-delà de 20 000 enregistrements, le total est alors un minimum ; `by_<attribut>` compte sous `null` les enregistrements sans valeur), `lists` (les pipes) et `entries` (`list`, `filter`, `fields`) qui rend `{entries, complete}`, avec le même plafond. Les enregistrements
sortent aplatis en `{id, attribut: valeur}`, sans emails ni téléphones. Les contacts (`people`) se comptent et se répartissent par un attribut à choix, sans liste nominative : `records` sur `people` est refusé, comme un `count` par nom ou par texte libre, et un filtre sur le nom ou l'identifiant d'un contact. Les structures et les entrées des pipes restent lisibles ligne à ligne ; dans un TDB publiable, ne publier que des agrégats. Le filtre suit le format de l'API Attio ; un filtre sur un attribut email ou téléphone est refusé, y compris à travers un chemin (`path`) vers un autre objet. Un
`count` sur toutes les structures prend une trentaine de secondes : il se fait dans `cron.py`, pas à l'ouverture.
`search_zendesk_tickets(search, sort_by=None, sort_order=None, max_results=100)` cherche des tickets, usagers masqués dans les sujets ; si le masquage est en panne, les lignes restent (nombre, dates, étiquettes) et le sujet est remplacé par une mention. `count_zendesk_views(view_ids)` renvoie
`{view_id: nombre}` et `zendesk_view_ticket_dates(view_id)` les seules dates de création des tickets d'une vue :
pas d'accès brut à l'API Zendesk, dont un tableau de bord n'a pas besoin. Tickets et
réponses Tally portent des données personnelles : ne publier que des agrégats.

`list_dashboards()` renvoie le catalogue des TDB actifs (slug, titre, description, site, catégorie, cron,
dates) et de leurs publications en ligne (environnement, date), sans auteur.

`VERSION` ne bouge que sur un changement incompatible (renommage, retrait, signature modifiée) ; un ajout
n'incrémente rien.

L'import hors façade est refusé à la création et à l'adoption d'un TDB, et à l'écriture de tout
fichier Python d'un TDB. Modifier des métadonnées (titre, tags, archivage) ne juge pas le code : les
TDB antérieurs à la façade la violent par construction, et leur migration n'a pas à passer par un
renommage. Le cron d'audit signale les non conformes sur le canal Slack d'alerte, seulement quand la
liste change — en observation, sans refuser la planification.

**Une PR ne retire pas en silence ce qu'un TDB utilise.** Chaque matin, le même cron publie dans le bucket
public de production l'inventaire des symboles du dépôt qu'utilisent les fichiers Python des TDB cronnés,
façade comprise — les noms des symboles seulement, sans les slugs, qui désigneraient des TDB non publiés. La
CI le confronte à l'arbre de la PR (`python -m web.facade_manifest`) : un symbole disparu fait échouer le job.
Un inventaire illisible ou vieux de plus de trois jours ne fait qu'avertir ; un fichier de TDB illisible sur
S3 fait échouer le cron plutôt que de publier un inventaire incomplet.

Si un besoin n'est pas couvert, élargir la façade (avec son test) plutôt que la contourner : c'est
là tout l'intérêt, un changement de contrat devient un acte visible.

#### Convention `data.json`

`cron.py` **doit** inclure un champ `metadata.generated_at` (date ISO `YYYY-MM-DD`) :

```json
{
  "metadata": {
    "generated_at": "2026-02-12",
    "source": "Matomo API - VisitsSummary.get"
  },
  "2025": { ... }
}
```

#### Activation

Le cron est activé/désactivé (`cron_enabled`) depuis l'UI `/cron`. À distinguer de `has_cron`, le flag structurel indiquant qu'un `cron.py` existe.

#### Lancement

```bash
python -m web.cron --batch tableaux-internes   # le lot des tableaux de bord
python -m web.cron --batch tableaux-publies    # le lot des publications
python -m web.cron --app slug         # un seul dashboard, hors cadence
python -m web.cron --list             # lister les cron découverts
python -m web.cron --dry-run --batch tableaux-internes   # montrer sans exécuter
```

Chaque lot est une ligne de `cron.json`, donc un conteneur. Les tableaux de bord tournent dans le
lot `tableaux-internes`, le seul dont la taille n'est bornée par aucun fichier du dépôt : il porte
pour cela un budget de temps. Les publications, partagées en externe, tournent à part dans
`tableaux-publies` : sans budget, elles ne sont jamais sautées, et chaque échec alerte Slack, pas
seulement le premier.

**Un run dont une requête a échoué est `degraded`.** Une requête en échec ne fait pas planter le
script : il continue et peut sortir sans erreur. Le run garde ses fichiers, apparaît à part dans le
récap Slack, et n'ouvre ni ne clôt d'alerte. Seuls les tableaux de bord et publications, via la façade,
sont suivis ainsi ; une requête ratée puis retentée avec succès compte aussi.

**Le budget borne le démarrage d'une tâche, pas sa fin.** Passé le budget, le lot cesse d'en lancer
de nouvelles et enregistre les restantes en `skipped` ; mais celle qui a démarré juste avant la
limite va jusqu'au bout de son propre timeout. La durée réelle du lot peut donc atteindre le budget
plus le timeout du dernier tableau de bord lancé.

#### Contraintes

- Timeout de 5 minutes par script
- stdout / stderr capturés et stockés en base (50 Ko max)
- Exit code 0 = succès, non nul = échec
- Les fichiers `.py` ne sont **pas servis** via `/interactive/` (404)
- Le cron n'accède qu'au dossier de son dashboard — pas de lecture inter-dashboards

#### UI

`/cron` liste tous les dashboards éligibles, leur dernier statut, et permet de déclencher ou toggler manuellement.

### Mode multi-sources : une déclinaison par lien

Un tableau de bord **multi-sources** sert plusieurs **déclinaisons** (un département, une structure,
un réseau…) avec le même écran et les mêmes calculs. Il remplace la duplication d'un TDB par
territoire : un seul dossier, un seul `cron.py`, un fichier de données par déclinaison.

Ce qui le définit :

- **Déclinaisons déclarées**, jamais devinées : `update_dashboard --add-variant clé=libellé`. Chaque
  déclinaison reçoit un **jeton** stable : sa clé (`?q=78`, `data/78.json`), ou un UUID généré par
  l'outil si le tableau est **obfusqué** (`update_dashboard --obfuscate-variants true|false`,
  seulement à la demande). Changer de mode est permis à tout moment : chaque déclinaison reçoit le
  jeton du nouveau mode, son fichier de données est renommé (interne et snapshots publiés), et les
  liens de l'ancien mode cessent de fonctionner. La table `dashboard_variants` fait foi ; un TDB devient
  multi-sources dès qu'une déclinaison lui est déclarée.
- **Un lien par déclinaison** : `/interactive/{slug}/?q=<jeton>`. La page lit `?q`, vérifie la forme
  du jeton avant toute requête, charge `data/<jeton>.json`, et n'affiche que cette déclinaison. Sans
  `?q` ou avec un jeton qui n'a pas la forme d'une clé : « Ce lien n'est pas valide ». Jeton bien formé sans fichier :
  « Ce lien n'est pas valide, ou les données ne sont pas encore disponibles » — la page ne peut pas
  distinguer un jeton inconnu d'une déclinaison pas encore calculée, faute de liste. Jamais de
  sélecteur, jamais de lien vers une autre déclinaison.
- **Dans l'application**, `/interactive/{slug}/` sans `?q` affiche l'index des déclinaisons et un
  lien vers la page d'édition. Cet index est rendu par le serveur : la publication, qui copie les
  fichiers du dossier, ne l'emporte pas.
- **Le cron** obtient ses déclinaisons par la façade, `list_variants()`, interroge la source **une
  seule fois** pour toutes les clés, puis écrit un fichier par déclinaison déclarée — et rien
  d'autre. Une déclinaison qui échoue n'empêche pas les autres : son fichier précédent est conservé
  et le run se termine en échec en nommant les clés fautives — code de sortie **3**, que le runner
  reconnaît comme un run partiel : les fichiers écrits sont conservés, le run est marqué en échec. Le fichier porte `metadata.key` et
  `metadata.label` ; obfusqué, jamais son propre jeton.
- **Matomo** enregistre la page sous `/interactive/{slug}/<clé>/`, pas sous le jeton : la page
  charge le conteneur Tag Manager **après** avoir posé `setCustomUrl`, et désactive Heatmap Session
  Recording, dont la requête de configuration porte l'URL réelle. La page déclare aussi
  `referrer: no-referrer`. Le gabarit `docs/dashboard-template-multi/` fait tout cela.
- **Obfusqué, le nom du fichier est le secret** : la confidentialité des déclinaisons repose sur le fait que
  personne ne peut lister le bucket public. C'est le cas : `ListObjects` anonyme répond `AccessDenied`
  sur les deux buckets Scaleway (vérifié le 2026-09-16), et les domaines `statistiques.inclusion.gouv.fr`
  répondent la page d'accueil à toute requête de listing. Ce prérequis vaut pour tout nouveau bucket.
- **Obfusqué, la publication et chaque rafraîchissement refusent** un dossier dont un fichier (page, script,
  données…) contient un jeton déclaré : raison `variant-token-exposed`, fichier nommé sur la page
  d'édition. Une liste de clés ou de libellés dans le code n'est pas un problème.

La page d'édition liste chaque déclinaison (clé, libellé, lien interne, lien public par publication
active, présence du fichier de données) et expose le mapping en JSON
(`/api/dashboards/{slug}/variants`). Retirer une déclinaison supprime son fichier interne et sa
copie dans chaque snapshot publié ; le lien public répond encore jusqu'au rafraîchissement suivant,
qui élague la copie publique — sans borne si ce rafraîchissement est en pause, ce que la commande signale. Un TDB converti (créé avant ce mode), obfusqué, qui déclare des déclinaisons est
signalé sur la page d'édition tant que sa page charge Matomo avant de lire `?q` ou ne déclare pas
`referrer: no-referrer`.

Création : `create_dashboard --multi-source`, **après accord explicite de l'utilisateur** (cf. le
skill). Le scaffold pose le gabarit de base puis `docs/dashboard-template-multi/` par-dessus.

### Modes non publiables

Les deux modes qui suivent — requêtes live via `/api/query` et persistance `dashboard_storage` — dépendent de l'endpoint `/api/query`, protégé par oauth2-proxy. **Un dashboard qui les utilise ne peut pas être publié** : il ne fonctionne que derrière une session authentifiée.

**Ne pas adopter ces modes sans avoir demandé confirmation explicite à l'utilisateur.** Par défaut, pré-calculer les données via `cron.py`.

#### Requêtes live via `/api/query`

À utiliser uniquement si `cron.py` n'est pas envisageable (temps réel strict, navigation aléatoire dans un gros jeu de données). Passer `--has-api-access true` via `update_dashboard` (flag `has_api_access` en DB).

```javascript
async function query(params) {
    const response = await fetch('/api/query', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(params)
    });
    return response.json();
}
```

**Matomo :**

```javascript
const result = await query({
    source: 'matomo',
    instance: 'inclusion',
    method: 'VisitsSummary.get',
    conversation_id: 'mon-dashboard-session-123',  // optionnel, pour audit
    params: {
        idSite: 117,
        period: 'month',
        date: '2025-12-01'
    }
});

if (result.success) {
    console.log(result.data);  // { nb_visits: 405574, ... }
} else {
    console.error(result.error);
}
```

**Metabase :**

```javascript
// SQL
const result = await query({
    source: 'metabase',
    instance: 'stats',       // ou 'datalake'
    database_id: 2,
    sql: 'SELECT * FROM candidats LIMIT 10'
});

// Carte sauvegardée
const result = await query({
    source: 'metabase',
    instance: 'stats',
    card_id: 123
});

// Format de réponse
{
    success: true,
    data: {
        columns: ['id', 'name', ...],
        rows: [[1, 'Alice'], [2, 'Bob']],
        row_count: 2
    },
    execution_time_ms: 234
}
```

**Instances disponibles :** voir `config/sources.yaml`. Les instances Metabase et Matomo y sont listées.

**Brevo** (`instance` et `method` obligatoires, mêmes méthodes que `query_brevo`) :

```javascript
const result = await query({
    source: 'brevo',
    instance: 'emplois',
    method: 'sends_by_template',
    params: { days: 30 }
});
// result.data : { days, truncated, templates: [{ templateId, count, lastDate }, { templateId: null, subject, count, lastDate }, ...] }
```

**Attio** (`method` obligatoire, mêmes méthodes que `query_attio`) :

```javascript
const result = await query({
    source: 'attio',
    method: 'entries',
    params: { list: 'sales', fields: ['stage'] }
});
// result.data : { entries: [{ id, parent_record_id, stage }], complete }
```

`count` relit tous les enregistrements de l'objet, par pages de 500 : une trentaine de secondes sur les structures, à
chaque ouverture de la page, et le `timeout` s'applique à chaque page, pas à l'ensemble. Le faire plutôt dans `cron.py`
avec `query_attio`, et lire le résultat depuis la page.

**Autres sources SQL** (`sql` obligatoire) : `data_inclusion`, `autometa_tables_db`, `dashboard_storage` et `appli_monrecap`.
La source `appli_monrecap` (façade : `query_appli_monrecap`) lit et écrit dans la base applicative Mon Récap, en production.
L'endpoint ne restreint pas les sources par dashboard : réserver cette source aux TDB qui en ont explicitement besoin.
Créer ou modifier un TDB qui l'utilise exige une confirmation écrite préalable de l'utilisateur (skill `appli_monrecap_db`).

#### Persistance dashboard_storage

Pour qu'un dashboard **lise et écrive des données persistantes** (tracking, assignations, notes, état), utiliser le schéma `dashboard_storage` de la base PostgreSQL applicative via l'endpoint `/api/query`. Activer le flag `has_persistence` en DB via `create_dashboard`/`update_dashboard`.

**Pourquoi pas de routes FastAPI ?** `web/` est baked dans l'image Docker et pas bind-mounté. Tout fichier créé ou modifié sous `/app/web/` atterrit dans le layer overlay du conteneur et disparaît au prochain restart. Ne jamais créer de routes, routers ou modules Python FastAPI depuis le conteneur (bloqué par hook en prod).

**Architecture :**

```
Frontend (JS) ──POST /api/query {source: "dashboard_storage"}──▶ FastAPI ──▶ PostgreSQL applicative
                                                                              (rôle restreint au schéma)
```

Le rôle PostgreSQL `dashboard_storage` n'a **aucun droit** sur le schéma `public` : les tables applicatives (conversations, messages…) sont hors d'atteinte, même via SQL brut.

**1. Créer la table** (côté agent, script Python — jamais depuis le frontend) :

```python
from lib.dashboard_api import query_storage

query_storage(
    sql="""
        CREATE TABLE IF NOT EXISTS dashboard_storage.myapp_tracking (
            id SERIAL PRIMARY KEY,
            item_id TEXT NOT NULL UNIQUE,
            status TEXT DEFAULT 'pending',
            note TEXT,
            updated_by TEXT,
            updated_at TIMESTAMP DEFAULT NOW()
        )
    """,
)
```

**2. Lecture / écriture depuis le frontend** — toute valeur issue d'une saisie passe par `params` (requête paramétrée), jamais par interpolation dans le SQL :

```javascript
const response = await fetch('/api/query', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
        source: 'dashboard_storage',
        sql: `INSERT INTO dashboard_storage.myapp_tracking (item_id, status, note, updated_by)
              VALUES (:item_id, :status, :note, :updated_by)
              ON CONFLICT (item_id) DO UPDATE
              SET status = EXCLUDED.status, note = EXCLUDED.note,
                  updated_by = EXCLUDED.updated_by, updated_at = NOW()
              RETURNING *`,
        params: { item_id: itemId, status: status, note: note, updated_by: userName }
    })
});
const result = await response.json();
```

**Règles :**

- **Schéma** — toujours `dashboard_storage.<table>`. Jamais de tables dans `public` (le rôle n'y a de toute façon aucun droit).
- **`params` obligatoire** pour toute valeur dynamique — paramètres nommés `:nom`.
- **Deux-points** — hors guillemets SQL, `:mot` est interprété comme paramètre nommé (échappement : `\:`). Les littéraux entre guillemets (`'12:30'`, URL) passent tels quels, et `::` (cast) est accepté. Toute valeur dynamique passe par `params`, jamais par interpolation.
- **Une seule instruction par requête** — le résultat (lignes, `row_count`) ne reflète que la dernière instruction d'un SQL multi-instructions, et le binding de `params` n'y est pas fiable. Une requête = une instruction.
- **Pas de DDL depuis le frontend** — seul l'agent (Python) exécute CREATE/ALTER.
- Les DDL et DML sans `RETURNING` renvoient un résultat vide avec `row_count` = lignes affectées.
- Le schéma legacy `matometa` est accessible via la même source (alias `matometa_db` accepté ; droits accordés à l'installation du rôle) ; ne plus y créer de nouvelles tables. L'ancienne persistance « datalake » via Metabase est dépréciée — ne plus l'utiliser pour du neuf. Pour les TDB legacy encore sur ce chemin : les DDL et DML sans `RETURNING` y renvoient une erreur Metabase (pas de ResultSet) alors que l'opération a bien été exécutée — ne pas traiter cette erreur comme un échec d'écriture.

### Performance

#### Éviter les requêtes N+1

**Mauvais :**
```javascript
// NON : une requête par site
for (const siteId of siteIds) {
    const data = await query({
        source: 'matomo',
        instance: 'inclusion',
        method: 'VisitsSummary.get',
        params: { idSite: siteId, period: 'month', date: '2025-12' }
    });
}
```

**Bon :**
```javascript
// OUI : batcher avec idSite=all ou des date ranges
const data = await query({
    source: 'matomo',
    instance: 'inclusion',
    method: 'VisitsSummary.get',
    params: { idSite: 'all', period: 'month', date: '2025-12' }
});
```

#### Cache et debounce

```javascript
const cache = new Map();

async function cachedQuery(params) {
    const key = JSON.stringify(params);
    if (cache.has(key)) {
        return cache.get(key);
    }
    const result = await query(params);
    cache.set(key, result);
    return result;
}

function debounce(fn, delay = 300) {
    let timeout;
    return (...args) => {
        clearTimeout(timeout);
        timeout = setTimeout(() => fn(...args), delay);
    };
}

searchInput.addEventListener('input', debounce(async (e) => {
    const results = await cachedQuery({ ... });
    render(results);
}));
```

## Composants du gabarit

| Besoin | Fonction de `components.js` |
|---|---|
| Filtres sur une ligne, qui commandent toute la page | `mountFilters` |
| Cartes de chiffres clés comparés à une référence | `renderKpis` |
| Graphique Chart.js, mis à jour sans être recréé (`format: formatPercent` pour un taux) | `createChart`, `updateChart` |
| Couleur et forme de point fixes par entité | `seriesStyles` |
| Regrouper les petites catégories sous « Autres » | `topAndOthers` |
| Tableau triable et paginé | `createTable` |

**Chiffres clés** — Préciser quel sens est bon pour l'indicateur (`better`) : une hausse ne l'est pas toujours. Pour un taux, passer son effectif (`count`) ; son évolution s'écrit en points, pas en pourcentage. Sans référence, ou si un volume de référence vaut zéro, la carte le dit au lieu d'afficher une évolution.

**« Autres »** — N'a de sens que pour des valeurs qui s'additionnent, jamais pour des taux.

**Volumes** — La page ne charge que ce qu'elle affiche : agréger le reste dans `cron.py`.

**TDB plus ancien** — Son `style.css` n'a ni les couleurs `--series-1` à `--series-8` ni les styles des composants : reprendre aussi ceux du gabarit en même temps que `components.js`.

**Multi-sources** — `components.js` est chargé par ce gabarit aussi ; y ajouter la balise Chart.js ci-dessous et le plan de page si besoin.

## Mise en forme

Police Marianne, palette DSFR et styles de base sont fournis par `style.css` du template. Ne pas réimporter la font ni redéfinir la palette. Pour toute extension, utiliser les variables CSS suivantes :

- **Accents :** `--navy`, `--periwinkle`, `--orange`, `--orange-light`
- **Graphiques :** `--series-1` à `--series-8`, à prendre **dans cet ordre** : c'est lui qui garde les couleurs voisines distinctes, y compris pour un daltonien. `--context` grise les séries secondaires, `--grid` sert à la grille. Ne pas colorer une série avec un accent
- **Évolutions :** `--green` (favorable), `--red` (défavorable), toujours avec un signe ou une flèche
- **Sémantique :** `--text`, `--text-muted`, `--accent`, `--accent-hover`, `--link`

## Choisir et lire un graphique

Ces règles disent le résultat à atteindre, pas la manière. Un cas particulier peut justifier une autre forme, tant que le lecteur n'est pas trompé.

### Ce que le lecteur doit pouvoir croire

Ces points demandent de connaître les données : `verify_dashboard` n'en contrôle qu'un, en partie, l'effectif des taux.

- **Période en cours** — Un mois entamé ne doit pas se lire comme une chute : l'exclure ou le distinguer.
- **Donnée manquante** — Une panne de collecte n'est pas un zéro : passer `null`, la courbe s'interrompt. Le cron du gabarit écrit `metadata.last_month`, le dernier mois attendu, tiré du calendrier : sans lui, une panne des derniers mois ne se voit pas.
- **Petits effectifs** — L'effectif se lit à côté de chaque taux. Ne pas classer un groupe de moins de 10 personnes.
- **Confidentialité** — Aucun croisement qui rende un candidat identifiable, surtout sur un TDB public : ne pas afficher une case de moins de 10 personnes, ni la laisser dans `data.json` ou déductible d'un total. Regrouper les petites cases dans `cron.py` plutôt que les masquer par `null` : une catégorie masquée n'est pas tracée et empêche toute comparaison.
- **Comparaisons justes** — Périodes de même durée, saison prise en compte, taux plutôt que volumes entre territoires de tailles différentes, même échelle entre graphiques à comparer. Si la définition ou le suivi d'un indicateur a changé, le signaler et ne pas comparer l'avant et l'après.
- **Entonnoirs** — Préciser le dénominateur de chaque taux et suivre la même population d'une étape à l'autre.
- **Contrôle** — Avant de livrer, comparer quelques valeurs affichées à la source.

### Ce que le lecteur doit comprendre

- **La réponse à sa question** — Partir de la question posée, pas du type de graphique. Un chiffre seul ou quelques valeurs à lire une à une n'ont pas besoin d'un graphique. Ne demander à l'utilisateur que ce que sa demande ne dit pas.
- **L'ordre** — Par valeur, « Autres » en dernier, sauf ordre naturel (mois, tranches d'âge, étapes).
- **Qui est qui** — Une couleur suit son entité : un filtre ne recolore pas les séries restantes. Ne jamais distinguer par la couleur seule.
- **La valeur exacte et son unité** — Accessibles sans l'infobulle : tableau de données ou texte alternatif.
- **Le contexte** — Une période, une référence ou un total ; les événements qui expliquent une variation ; un seuil nommé avec sa valeur.
- **Ce que commande un filtre** — Tout ce qui se trouve sous lui, et rien d'autre.

Toute donnée externe est échappée avant affichage (`textContent`, pas `innerHTML`).

### Ce que `verify_dashboard` mesure

| Constat | Verdict |
|---|---|
| Barres qui ne partent pas de zéro | Échec |
| Double axe : deux échelles différentes superposées. Faire deux graphiques, ou mettre les séries en base 100 | Échec |
| Série tracée sur un axe caché, à une autre échelle | Avertissement |
| Données qui occupent moins du quart de l'axe | Avertissement |
| Plus de 8 couleurs dans un graphique | Avertissement |
| Taux sans effectif déclaré, ou calculé sur moins de 10 personnes | Avertissement |

L'effectif d'un taux ne se devine pas à l'écran, il se déclare : `counts` sur la série Chart.js (un effectif par point), `data-count` sur l'élément HTML qui affiche le taux. `updateChart` et `renderKpis` le font à partir de `counts` et `count`.

Ces mesures portent sur les graphiques Chart.js et, pour les taux, sur le texte hors tableaux. Avec D3 ou Plot, appliquer les mêmes exigences à la main.

## Graphiques

Charger une version figée, avec son contrôle d'intégrité : reprendre les balises ci-dessous telles quelles.

### Chart.js (simple)

Désactiver l'animation initiale de Chart.js : elle tend à déformer la lecture des données. Les animations sont utilisables avec parcimonie et à propos.

```html
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.5.1/dist/chart.umd.js" integrity="sha384-hfkuqrKeWFmnTMWN31VWyoe8xgdTADD11kgxmdpx2uyE6j5Az5uZq6u6AKYYmAOw" crossorigin="anonymous"></script>
<canvas id="chart"></canvas>

<script>
new Chart(document.getElementById('chart'), {
    type: 'bar',
    data: {
        labels: ['Jan', 'Fév', 'Mar'],
        datasets: [{
            label: 'Visites',
            data: [120, 150, 180],
            backgroundColor: '#006ADC'
        }]
    },
    options: {
        animation: false,
        plugins: {
            legend: { display: false }
        }
    }
});
</script>
```

### D3.js / Observable Plot (complexe)

```html
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js" integrity="sha384-CjloA8y00+1SDAUkjs099PVfnY2KmDC2BZnws9kh8D/lX1s46w6EPhpXdqMfjK6i" crossorigin="anonymous"></script>
<script src="https://cdn.jsdelivr.net/npm/@observablehq/plot@0.6.17/dist/plot.umd.min.js" integrity="sha384-JUpn2GgRr0gxU0xOBd8D8P634jhRCwobtG8G2MMEkX1RnGJ7/FJNnuukpfT+H2w1" crossorigin="anonymous"></script>

<div id="chart"></div>

<script>
const data = [
    { month: 'Jan', visits: 120 },
    { month: 'Fév', visits: 150 },
    { month: 'Mar', visits: 180 }
];

const chart = Plot.plot({
    marks: [
        Plot.barY(data, { x: 'month', y: 'visits', fill: '#006ADC' })
    ],
    style: { fontFamily: 'Marianne' }
});

document.getElementById('chart').append(chart);
</script>
```

## Gestion d'erreur

```javascript
async function safeQuery(params) {
    try {
        const result = await query(params);
        if (!result.success) {
            showError(`Erreur : ${result.error}`);
            return null;
        }
        return result.data;
    } catch (e) {
        showError('Impossible de contacter le serveur');
        return null;
    }
}

function showError(message) {
    const el = document.getElementById('error');
    el.textContent = message;
    el.hidden = false;
}
```

## Accessibilité

- HTML sémantique (`<a>` ou `<button>`, pas `<div onclick>`)
- `aria-label` sur les boutons icône seule
- Contraste WCAG AA (4.5:1 pour le texte)
- Navigation clavier
- États de chargement et messages d'erreur explicites

## Déploiement (privé)

Les dashboards sont servis sous `/interactive/{dossier}/`. Pas d'étape de build — FastAPI sert les fichiers directement depuis `data/interactive/`.

```
/interactive/mon-dashboard/
```

**Toujours utiliser des URLs relatives** (commençant par `/`) pour lier vers des dashboards ou des fichiers.

## Modification

Un dashboard peut être modifié depuis n'importe quelle conversation, du moment que l'utilisateur précise lequel. Identifier le dossier concerné dans `data/interactive/`, appliquer les changements, puis **toujours donner à l'utilisateur le lien relatif du dashboard**, seul sur sa ligne (`[titre](/interactive/{dossier}/)`), pour qu'il puisse constater la mise à jour directement.

### À côté de la conversation

« Discuter » (liste et fiche des tableaux de bord) ouvre une conversation avec le tableau de bord à côté ; un lien `/interactive/<slug>/` cliqué dans une conversation l'y ouvre aussi. Seul sur sa ligne ou dans son élément de liste, le lien d'un tableau de bord déclaré, ou son adresse nue, s'affiche comme une carte (titre, propriétaire, « Ouvrir à côté », « Plein écran ») ; dans une phrase, c'est un lien. La carte d'un lien vers une déclinaison, un filtre ou un onglet ajoute au titre le texte du lien : deux liens de textes différents se distinguent.

L'adresse de la conversation dit ce qui est ouvert (`/c/<id>?tdb=<slug>`, et `&q=<jeton>` pour une déclinaison) : l'enregistrer ou l'envoyer rouvre le tableau de bord à côté ; sans elle, rien ne s'ouvre. Les filtres et le défilement ne sont gardés que dans l'onglet.

Chaque question part avec ce que la page affiche : adresse, champs visibles, boutons choisis, onglet actif ; vingt réglages au plus, ceux que la personne a changés d'abord. Un champ sans `<label>` est dit par son nom dans le code : une étiquette se lit mieux. Pour les boutons, `aria-pressed` (ou la classe `active`) dit lequel est choisi, et `aria-selected` pour les onglets. Le texte d'un commentaire (`textarea`) n'est pas transmis. L'agent apprend aussi à qui est le tableau de bord, et si c'est la personne qui écrit.

Au-dessus du champ de saisie, « Sur : <titre> » dit quel tableau de bord accompagne la question. Sa croix l'écarte : les questions partent sans lui jusqu'à ce que la personne le remette ou ouvre un tableau de bord depuis le fil. Suivre un lien dans le panneau ne le remet pas.

Ce tableau de bord est aussi la **cible** : le seul qu'une demande peut modifier. Quand il n'y en a pas, l'agent la choisit lui-même par `update_dashboard` ou `create_dashboard` ; une ligne du fil le dit et le tableau de bord s'ouvre à côté pour la personne qui a posé la question, sauf si elle écrit dans celui qui est ouvert, en a ouvert ou fermé un entre-temps, ou si le tableau de bord est multi-sources (sa déclinaison reste à choisir). Un tableau de bord créé s'ajoute à la cible sans prendre la place de celui qui est ouvert. Passer à un autre demande l'accord de la personne. Une demande groupée, acceptée une fois, en a plusieurs. Tant que la réponse n'est pas finie, « Demande en cours » dit au-dessus du champ de saisie ce qu'elle modifie, si ce n'est pas le tableau de bord ouvert ; « Sur : <titre> » reste ce qui accompagne le message suivant. Les scripts refusent une autre cible ; une écriture directe dans les fichiers n'est pas encore contrôlée.

À partir de 992 px de large (tablette en paysage comprise), la conversation et le tableau de bord sont côte à côte ; en dessous, un sélecteur passe de l'un à l'autre. Le menu de gauche se replie en une colonne d'icônes par un bouton, sur toutes les pages, et de lui-même côte à côte. Le choix est retenu dans le navigateur, à part pour le côte à côte.

Pendant une réponse et juste après, la page ouverte se met à jour dès que les fichiers modifiés sont sur S3, sans rechargement visible : le défilement et les filtres changés par la personne sont gardés, et ceux qui n'ont pas pu être remis sont nommés en tête du panneau. Une version qui échoue laisse la précédente affichée. Dès qu'une page a enregistré quelque chose, qu'elle soit déclarée `has_persistence` ou non, plus aucun de ses champs n'est rejoué : la nouvelle version relit ce qui est enregistré, et la personne la demande elle-même si elle avait changé quelque chose, filtres compris. Un texte écrit depuis le dernier enregistrement, ou que le serveur a refusé, est remis dans son champ sans être enregistré. L'interface l'avertit de ce qui ne peut pas être gardé avant de montrer une nouvelle version ; un rechargement, lui, perd un texte écrit avant qu'un autre champ ne soit enregistré. Tant que la personne écrit dans un champ, la nouvelle version attend qu'elle la demande. Un bouton qui enregistre, envoie, exporte, supprime ou change de page n'est jamais recliqué, et les autres boutons de son groupe non plus.

Limite : les scripts d'une nouvelle version s'exécutent une fois dans un cadre caché avant qu'elle ne s'affiche ; une page qui écrit dès son chargement écrit donc aussi à ce moment-là, même si la version n'est finalement pas montrée.

## Tags valides

Valeurs contrôlées pour les champs `website` et `tags` des skills `create_dashboard`/`update_dashboard`.

### Produits (champ `website`)
- `emplois` — Emplois
- `dora` — Dora
- `marche` — Marché
- `communaute` — Communauté
- `pilotage` — Pilotage
- `plateforme` — Plateforme
- `rdv-insertion` — RDV-Insertion
- `mon-recap` — Mon Récap
- `multi` — Multi-produits

### Thèmes (champ `tags`)

**Acteurs :** `candidats`, `prescripteurs`, `employeurs`, `structures`, `acheteurs`, `fournisseurs`

**Concepts métier :** `iae`, `orientation`, `depot-de-besoin`, `demande-de-devis`, `commandes`

**Métriques :** `trafic`, `conversions`, `retention`, `geographique`

### Types de demande (champ `tags`)
- `extraction` — extraction de données
- `analyse` — analyse / rapport
- `meta` — méta / outillage

(`appli` est déprécié : tous les TDB sont des « applis » par définition désormais.)

### Sources (champ `tags`)
- `matomo`, `stats`, `datalake`, etc.

**Conventions sur les noms de tags** : lowercase, kebab-case (espaces → tirets). Les tags suivants ont été dépréciés/fusionnés et ne doivent pas être réutilisés : `appli`, `dashboard`, `dev`, `metabase`, `contact` (→ `contacts`), `orientations` (→ `orientation`), `rétention` (→ `retention`), `cross-produit` (→ `multi-produits`), `multi` (→ `multi-produits`).
