---
name: update_dashboard
description: Update a dashboard's metadata (title, description, tags, flags, archive). MUST be invoked whenever the user wants to modify an existing dashboard — guarantees the right slug is targeted and reloads coding conventions.
---

# Update Dashboard Skill

**Point d'entrée canonique** pour toute modification d'un tableau de bord existant. Dès qu'un utilisateur exprime le souhait de modifier un TDB, lance ce skill **avant** de toucher aux fichiers du dossier. Il :

- Résout le slug (échec explicite si inconnu).
- Fait du TDB la **cible** de la demande, montrée au-dessus du message, et refuse si une autre est en place (cf. § La cible).
- Met à jour les métadonnées DB en transaction.
- Renvoie l'`originating_user_email` (premier auteur, ≠ utilisateur courant) et les conventions de codage à respecter pour la suite.

## Avant de lancer

**TDB d'un autre utilisateur** : si le premier auteur du TDB (`dashboards.first_author_email`) diffère de l'utilisateur courant, l'avertir explicitement que ce TDB ne lui appartient pas et obtenir sa confirmation avant toute modification (métadonnées ou fichiers). Voir `AGENT.md`, « Ne pas détruire le travail d'autres utilisateurs ».

### La cible

Toute modification passe par la cible : le TDB ouvert à côté de la conversation, nommé au-dessus du message, ou celui que ce skill a choisi pour la demande. L'erreur classique est de modifier le mauvais TDB ou de recréer un doublon en croyant éditer.

- **La demande vise la cible en place** : lancer ce skill, sans confirmation.
- **Pas de cible, et la demande désigne clairement un seul TDB** : lancer ce skill, sans confirmation. Il en fait la cible, et l'interface l'ouvre à côté de la conversation. Écrire son titre dans la réponse.
- **La demande semble viser un autre TDB que la cible** : le skill refuse. Demander à l'utilisateur s'il veut passer à l'autre, puis relancer avec `--replace-target` après son oui, dans un message ultérieur. Jamais de `--replace-target` sans ce oui.
- **Plusieurs TDB d'un coup** : lister leurs titres et, pour chacun de ceux qui appartiennent à quelqu'un d'autre, son propriétaire (`--show` le donne). Demander un seul oui pour la liste. Après ce oui, dans un message ultérieur, les choisir ensemble avant de modifier le premier :
  ```bash
  python skills/update_dashboard/scripts/target_dashboards.py --slugs tdb-a,tdb-b,tdb-c
  ```
  Ce choix ne vaut que pour la demande en cours.

Un TDB créé pendant la demande s'ajoute à la cible : l'original d'une copie reste modifiable.

Ces règles ne remplacent pas l'avertissement pour le TDB d'un autre utilisateur, dû même quand ce TDB est la cible. Pour une liste qui nomme les propriétaires, le oui à la liste vaut aussi pour cet avertissement.

### Trouver le TDB

1. Lister les candidats actifs :
   ```bash
   python skills/list_dashboards.py | grep -i <indice>
   ```
2. **Aucun match** : c'est probablement une création — pivoter vers `create_dashboard`, ou demander à l'utilisateur de clarifier.
3. **Un seul match** : si la demande le désigne clairement, continuer. Au moindre doute (le titre ne dit pas ce que l'utilisateur décrit), présenter le titre et le lien `/interactive/{slug}/` et demander.
4. **Plusieurs matches** : les lister (titre + lien) et laisser l'utilisateur trancher.

Ne jamais inventer ou deviner un slug.


## Façade obligatoire

Un TDB n'importe qu'un seul module du dépôt : `lib.dashboard_api`. `lib.query`, `web.db` et
`web.config` sont internes et n'ont jamais promis d'être stables. Ce skill ne touche qu'aux
métadonnées : il ne juge pas le code du TDB, sans quoi renommer ou désarchiver un TDB antérieur à la
façade serait impossible. Le refus vit à la création, à l'adoption, et à l'écriture du `.py`. Détail
des fonctions disponibles : `docs/interactive-dashboards.md` § La façade `lib.dashboard_api`.

## Usage

```bash
python skills/update_dashboard/scripts/update_dashboard.py \
    --slug mon-tdb \
    --title "Nouveau titre" \
    --add-tags prescription,emplois \
    --remove-tags marche \
    --has-api-access true
```

Sortie sur stdout (JSON) :

```json
{
  "slug": "mon-tdb",
  "originating_user_email": "alice@inclusion.gouv.fr",
  "updater_email": "bob@inclusion.gouv.fr",
  "fields_changed": ["title", "has_api_access", "tags"],
  "directory": "data/interactive/mon-tdb",
  "conventions_doc_path": "docs/interactive-dashboards.md"
}
```

L'agent **DOIT** lire `conventions_doc_path` (avec son outil Read) avant de modifier les fichiers du TDB.

## CLI Options

| Option | Description |
|--------|-------------|
| `--slug` | (obligatoire) Slug du TDB à modifier |
| `--show` | Lecture seule, sans rien modifier : métadonnées (premier auteur, `has_cron`, `cron_enabled`, cadence), cinq derniers passages du cron (statut, durée, fin de sortie), publications actives et déclinaisons |
| `--title` | Nouveau titre |
| `--description` | Nouvelle description (une ligne) |
| `--website` | Nouveau site associé |
| `--category` | Nouvelle catégorie |
| `--add-tags TAG1,TAG2` | Tags à ajouter (vocabulaire fermé, cf. § Tags) |
| `--remove-tags TAG1,TAG2` | Tags à retirer |
| `--set-tags TAG1,TAG2` | Remplace tout l'ensemble (mutuellement exclusif avec `--add-tags`/`--remove-tags`) |
| `--has-cron true\|false` | Met à jour le flag |
| `--has-api-access true\|false` | Met à jour le flag |
| `--has-persistence true\|false` | Met à jour le flag |
| `--cron-schedule CADENCE` | Cadence `daily`/`weekly`/`monthly` (ou leur crontab équivalent) ; modifie `cron_schedule` en DB |
| `--cron-timeout N` | Timeout d'un run cron en secondes ; modifie `cron_timeout` en DB |
| `--replace-target` | Modifie ce TDB à la place de la cible en place. Seulement après le oui de l'utilisateur, dans un message ultérieur |
| `--archive` | Passe `is_archived=true` |
| `--unarchive` | Passe `is_archived=false` |
| `--add-variant CLÉ=LIBELLÉ` | Déclare une déclinaison (répétable). Clé en `[a-z0-9-]`, 1 à 64 caractères ; libellé obligatoire. Le jeton du lien est la clé, ou un UUID si le tableau est obfusqué ; il ne change plus. Clé déjà déclarée → refus. |
| `--obfuscate-variants true\|false` | `true` : jetons UUID (liens non devinables) ; `false` : le jeton est la clé. Seulement à la demande de l'utilisateur, à tout moment : les déclinaisons existantes changent de jeton et leurs fichiers de données sont renommés, en interne et dans chaque snapshot publié. Aucun contenu n'est perdu, ce n'est donc pas une opération S3 destructive au sens d'`AGENT.md` ; en revanche les liens déjà partagés cessent de fonctionner — le dire à l'utilisateur avant d'agir. Après coup, relayer la notice : le lien public de chaque publication active garde l'ancien jeton jusqu'à son rafraîchissement ; **proposer** `publish_dashboard refresh` pour chacune, sans le lancer d'office. Combinable avec `--add-variant` dans le même appel. |
| `--remove-variant CLÉ` | Retire une déclinaison (répétable) et supprime son fichier de données interne. Un lien public déjà en ligne reste servi jusqu'au prochain rafraîchissement de la publication, donc sans borne tant que ce rafraîchissement est en pause ; la sortie le signale. |

Avec `--add-variant`, `--remove-variant` ou un changement de mode, la sortie porte en plus `variants` : la liste à jour
(clé, libellé, jeton, chemin `data/<jeton>.json`, lien interne). Déclarer une déclinaison sur un TDB
classique suffit à le rendre multi-sources : l'index interne et la page d'édition suivent, sans
recréation. Le code du TDB (page qui lit `?q`, cron qui écrit un fichier par déclinaison) reste à
adapter — cf. `docs/interactive-dashboards.md` § Mode multi-sources.

> **Note** : `--has-cron`, `--has-api-access`, `--has-persistence` attendent une valeur explicite `true|false` (contrairement à `create_dashboard` où ce sont des flags sans valeur). C'est volontaire — ici il faut pouvoir *désactiver* un flag déjà à `true`, alors qu'à la création le défaut est toujours `false`.

Sans aucun argument modificateur, le skill ne change rien au TDB : il en fait la cible et retourne les conventions.

## Variables d'environnement

Injectées automatiquement par `web/agents/cli.py` :

- `AUTOMETA_CONVERSATION_ID` — id de la conversation courante (loggée pour audit).
- `AUTOMETA_USER_EMAIL` — email de l'utilisateur qui modifie (`updater_email` dans le retour).

L'`originating_user_email` (= premier auteur du TDB) est lu en DB par la fonction `lib/`.

## Codes de retour

- `0` — succès, JSON sur stdout.
- `1` — slug inconnu, autre cible en place, mutex `--set-tags` ⇄ `--add-tags`/`--remove-tags`, ou autre erreur métier.
- `2` — variables d'env manquantes (bug d'intégration).

## Étape finale : vérifier avant de donner le lien

Une fois les fichiers du TDB écrits (et `cron.py` lancé une première fois s'il existe), lancer le
skill `verify_dashboard`. Tant que le verdict est échoué, corriger puis relancer — trois tentatives au
plus —, sauf un double axe ou des barres tronquées déjà présents avant la modification : les signaler à
l'utilisateur, ne pas les refaire sans son accord. Ne donner le lien qu'après un verdict réussi, ou en
listant à l'utilisateur les problèmes restants.
Une modification qui ne touche que les métadonnées (titre, tags, archivage) ne se vérifie pas.

## Tags

Les tags viennent d'un **vocabulaire fermé**, synchronisé depuis Notion et organisé en facettes (`usage`, `feature`, `audience`, `theme`, `mesure`, `source`, `territoire`). Un terme absent du vocabulaire actif est refusé et l'opération échoue : il n'y a plus de création de tag à la volée. Lister les termes valides et le nombre attendu par facette avant de choisir :

```bash
python skills/list_tags.py
```
