---
name: create_dashboard
description: Create a new dashboard (TDB) — scaffolds files and inserts a row in the dashboards table. Use this skill instead of writing files directly.
---

# Create Dashboard Skill

> Avant d'écrire : relire chaque chiffre contre les sorties d'outil, et poser la question si la cible est ambiguë (`AGENT.md`, « Chiffres et affirmations »).

Crée un nouveau tableau de bord (TDB) : copie le template dans `data/interactive/{slug}/`, insère la ligne `dashboards` + tags. Chemin **unique** de création côté agent — ne jamais écrire les fichiers à la main.

Le TDB créé s'ajoute à la **cible** de la demande. L'interface l'ouvre à côté du fil s'il n'y en a pas déjà un ; sinon celui qui est ouvert reste, et une ligne du fil mène au nouveau.

## Avant de créer

**Vérifier qu'aucun TDB proche n'existe déjà.** L'erreur classique est de créer un doublon en croyant qu'il s'agit d'un nouveau TDB alors que l'utilisateur veut modifier l'existant.

1. Lister les candidats actifs sur le thème :
   ```bash
   python skills/list_dashboards.py | grep -i <thème ou mots-clés>
   ```
2. **Aucun match** : c'est bien une création — continuer.
3. **Match proche** (par titre, slug ou sujet) : présenter le candidat à l'utilisateur (titre + lien `/interactive/{slug}/`) et lui demander s'il préfère modifier l'existant via `update_dashboard` plutôt que créer un nouveau TDB.
4. **Slug envisagé déjà pris en DB** : le skill échouera avec `Slug already exists`. Pivoter vers `update_dashboard` après confirmation.
5. **Dossier existant mais non enregistré** (app legacy) : utiliser `--adopt` pour créer la ligne DB sans toucher aux fichiers.


## Tableau de bord multi-sources : proposer, puis obtenir l'accord explicite

Un TDB **multi-sources** sert plusieurs **déclinaisons** (un département, une structure, un réseau…)
avec le même écran et les mêmes calculs : un seul dossier, un seul `cron.py`, et un fichier de
données par déclinaison, `data/<jeton>.json`. Chaque déclinaison a son propre lien,
`/interactive/{slug}/?q=<jeton>` ; sans jeton valide la page est un cul-de-sac, et rien dans le
dossier ne les énumère. Le jeton est la clé (`?q=78`), ou un UUID quand le tableau est obfusqué. C'est ce qui remplace la duplication d'un TDB par territoire.

**Quand le proposer** : dès que la demande vise plusieurs territoires, structures ou entités sur un
même écran (« un tableau par département », « le même TDB pour chaque CCAS », « une version par
GT »), ou qu'un TDB existant est demandé « pour un autre territoire ». Dans ce cas :

1. Dire à l'utilisateur ce que change ce mode : un seul TDB, des liens distincts non listés, les
   déclinaisons déclarées une à une, des liens lisibles (`?q=78`) sauf si l'utilisateur veut des
   liens non devinables.
2. **Attendre son accord explicite** avant de créer avec `--multi-source`. Un silence ou une
   demande ambiguë n'est pas un accord : créer alors un TDB classique, ou reposer la question.
3. Après création, si l'utilisateur veut des liens non devinables, `update_dashboard
   --obfuscate-variants true`, de préférence avant la première déclinaison : basculer plus tard
   change les liens déjà partagés. Puis déclarer les
   déclinaisons avec `update_dashboard --add-variant clé=libellé`, puis
   adapter `cron.py` : une requête en une seule passe pour toutes les clés, puis un fichier par
   déclinaison déclarée via `list_variants()`. Jamais de fichier de liste ; obfusqué, jamais le
   jeton dans le contenu d'un fichier.

Un TDB déjà enregistré bascule en multi-sources dès qu'une déclinaison lui est déclarée : pas
besoin de le recréer. Lire `docs/interactive-dashboards.md` § Mode multi-sources avant d'écrire le
code.

## Façade obligatoire

Un TDB n'importe qu'un seul module du dépôt : `lib.dashboard_api`. `lib.query`, `web.db` et
`web.config` sont internes et n'ont jamais promis d'être stables. Le skill **refuse** un dossier dont
un `.py` importe hors de la façade — migrer les imports avant de relancer. Détail des fonctions
disponibles : `docs/interactive-dashboards.md` § La façade `lib.dashboard_api`.

## Usage
```bash
python skills/create_dashboard/scripts/create_dashboard.py \
    --slug mon-tdb \
    --title "Mon tableau de bord" \
    --description "Description courte (une ligne)" \
    --website emplois \
    --category "Analyse de trafic" \
    --tags explo,prescription,emplois,trafic \
    --has-cron
```

Sortie sur stdout (JSON) :

```json
{
  "slug": "mon-tdb",
  "directory": "data/interactive/mon-tdb",
  "first_author_email": "alice@inclusion.gouv.fr",
  "conversation_id": "uuid-of-creating-conversation",
  "created_at": "2026-05-08T14:32:11+00:00"
}
```

## CLI Options

| Option | Required | Description |
|--------|----------|-------------|
| `--slug` | yes | Slug du TDB (lowercase, kebab-case, regex `^[a-z0-9]+(-[a-z0-9]+)*$`) |
| `--title` | yes | Titre lisible |
| `--description` | yes | Description courte (une ligne, va dans le frontmatter) |
| `--website` | | Site associé (`emplois`, `dora`, `marche`, etc.) |
| `--category` | | Catégorie libre |
| `--tags` | | Tags CSV, tous pris dans le vocabulaire synchronisé (cf. § Tags) |
| `--has-cron` | | Inclure `cron.py` du template + flag DB à `true` |
| `--has-api-access` | | Flag DB à `true` (TDB qui appelle `/api/query` en live, **non publiable**) |
| `--has-persistence` | | Flag DB à `true` (TDB qui écrit dans le datalake, **non publiable**) |
| `--cron-schedule` | | Cadence `daily`/`weekly`/`monthly` (ou leur crontab équivalent) ; défaut chaque nuit |
| `--cron-timeout` | | Timeout d'un run cron en secondes |
| `--adopt` | | Enregistre un dossier `data/interactive/{slug}/` **existant** sans scaffold (ligne DB + tags uniquement). Échec si le dossier n'existe pas ou si le slug est déjà enregistré. |
| `--multi-source` | | Scaffold multi-sources (page qui lit `?q=<jeton>`, cron qui produit un fichier par déclinaison, dossier `data/`). **Uniquement après accord explicite de l'utilisateur**, cf. § Tableau de bord multi-sources. |

## Variables d'environnement

Injectées automatiquement par `web/agents/cli.py` au démarrage du sous-process agent :

- `AUTOMETA_CONVERSATION_ID` — id de la conversation courante (persisté dans `dashboards.created_in_conversation_id`).
- `AUTOMETA_USER_EMAIL` — email de l'utilisateur qui crée (persisté dans `dashboards.first_author_email`).

Si l'une manque, le script échoue avec code retour non nul.

## Codes de retour

- `0` — succès, JSON sur stdout.
- `1` — slug invalide, slug déjà pris, ou autre erreur métier.
- `2` — variables d'env manquantes (bug d'intégration).

## Étape finale : vérifier avant de donner le lien

Une fois les fichiers du TDB écrits (et `cron.py` lancé une première fois s'il existe), lancer le
skill `verify_dashboard`. Tant que le verdict est échoué, corriger puis relancer — trois tentatives au
plus. Ne donner le lien qu'après un verdict réussi, ou en listant à l'utilisateur les problèmes
restants.

## Conventions de codage

Avant d'écrire le code du TDB (HTML/JS/cron.py), lire `docs/interactive-dashboards.md` pour respecter les conventions (vanilla JS, pas de framework, palette DSFR, structure des fichiers, modes `cron.py` vs `/api/query`).

Un `cron.py` ne lit et n'écrit que dans le dossier de son propre dashboard : il ne référence jamais un autre dashboard (`../autre/` ou `/app/data/interactive/autre/`), il régénère ses données depuis la source primaire.

Le modèle HTML contient, dans le `<head>`, un script d'appel du tag manager de Matomo. Il faut le laisser, sauf instruction contraire explicite. Il reprend le script de `base.html`, mais avec les valeurs en dur : le template est copié tel quel, sans rendu Jinja.

```html
<!-- Matomo Tag Manager -->
<script>
var _mtm = window._mtm = window._mtm || [];
_mtm.push({'mtm.startTime': (new Date().getTime()), 'event': 'mtm.Start'});
(function() {
  var d = document, g = d.createElement('script'), s = d.getElementsByTagName('script')[0];
  g.async = true;
  g.src = 'https://matomo.inclusion.gouv.fr/js/container_TvNd7LvK.js';
  s.parentNode.insertBefore(g, s);
})();
</script>
```

## Tags

Les tags viennent d'un **vocabulaire fermé**, synchronisé depuis Notion et organisé en facettes (`usage`, `feature`, `audience`, `theme`, `mesure`, `source`, `territoire`). Un terme absent du vocabulaire actif est refusé et l'opération échoue : il n'y a plus de création de tag à la volée. Lister les termes valides et le nombre attendu par facette avant de choisir :

```bash
python skills/list_tags.py
```
