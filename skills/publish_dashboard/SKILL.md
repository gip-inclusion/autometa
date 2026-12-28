---
name: publish_dashboard
description: Publish (staging ou production), dépublier, rafraîchir, ou lister les publications d'un tableau de bord. MUST be invoked whenever the user wants to make a dashboard public, change its public version, take a published version offline, or check what's published — garantit que le snapshot immuable, la ligne `dashboard_publications`, et le push/clear du bucket public passent TOUS par `web.publications` (jamais de S3 brut).
---

# Publish Dashboard Skill

**Point d'entrée canonique** pour publier, dépublier, ou consulter les publications d'un tableau de bord. Dès qu'un utilisateur exprime le souhait de mettre un TDB en ligne, de retirer une version, ou simplement de savoir ce qui est publié, lance ce skill **avant** toute autre action.

Ne jamais pousser des fichiers directement sur S3 et ne jamais insérer / modifier `dashboard_publications` à la main : ce skill orchestre l'ensemble du flux (snapshot immuable Autometa → push bucket public → ligne DB) et la dépublication symétrique (soft-delete + suppression bucket public, snapshot Autometa conservé pour l'audit).

## Avant de lancer

**Confirmer explicitement la cible avec l'utilisateur** :

- **Publier** : demander confirmation du `slug` ET de l'environnement (`staging` ou `production`). La production est servie sur `statistiques.inclusion.gouv.fr/dashboards/{slug}` et écrase la version prod précédente (qui passe en `unpublished_at`).
- **Dépublier** : demander confirmation du `publication_id` (court, 6 caractères). Si l'utilisateur ne le connaît pas, lancer d'abord `list --slug <slug>` et présenter les options actives.
- **Rafraîchir** : recopie le snapshot d'une publication vers son lien public, sans changer d'URL. À proposer après un changement de mode des jetons (`update_dashboard --obfuscate-variants`), jamais lancé sans l'accord de l'utilisateur. Refusé si la publication est dépubliée ou son rafraîchissement en pause.
- **Lister** : pas de confirmation nécessaire — c'est une lecture.

Ne jamais inventer un slug ou un `publication_id`. Si plusieurs publications correspondent (cas typique du staging avec plusieurs versions actives), les présenter avant de dépublier.

## Ce que devient une version publiée

- La version publiée est un instantané du dossier du TDB au moment de la publication. Modifier le TDB ne la change pas : il faut republier.
- Si l'instantané contient un `cron.py`, c'est cette copie qui tourne, à la cadence du TDB, et met à jour les données de l'instantané puis le lien public. `refresh` recopie seulement l'instantané, sans lancer de `cron.py`. Ni l'un ni l'autre ne reprend le dossier du TDB.
- Aucune commande ne revient à un instantané précédent : corriger le TDB, puis republier.
- Pour savoir ce que montre le lien public, lire l'adresse publique elle-même (`url` rendue par `list`), pas le dossier du TDB. Pour une déclinaison, lire `<url>/data/<jeton>.json`.
- L'instantané (`s3.publications.download("<slug>/<publication_id>/index.html")`, `from web import s3`) ne vaut pour le lien public que si le dernier rafraîchissement a réussi et qu'aucune déclinaison ni le mode des jetons n'a changé depuis. Ne jamais dire que des données sont hors ligne d'après l'instantané seul : le lien public les sert jusqu'au prochain rafraîchissement réussi, sans limite s'il est en pause.

## Bloqueurs côté serveur

`web.publications.publish()` lève `PublicationBlocked` (code retour `1`) si :

- le TDB n'existe pas,
- il est archivé (`is_archived = true`),
- il utilise l'API query (`has_api_access` ou `has_persistence`), donc ne peut pas être servi en statique,
- le snapshot serait vide (aucun fichier sous `interactive/{slug}/`).

Ces vérifications sont systématiques et serveur — ne pas tenter de les contourner.

## Usage

```bash
# Publier en staging
python skills/publish_dashboard/scripts/publish_dashboard.py publish \
    --slug mon-tdb --env staging

# Publier en production (écrase la version prod précédente)
python skills/publish_dashboard/scripts/publish_dashboard.py publish \
    --slug mon-tdb --env production

# Lister les publications actives (ajouter --all pour inclure les dépubliées, audit)
python skills/publish_dashboard/scripts/publish_dashboard.py list \
    --slug mon-tdb

# Rafraîchir le lien public d'une publication
python skills/publish_dashboard/scripts/publish_dashboard.py refresh \
    --publication-id vxgbu3

# Dépublier une version précise
python skills/publish_dashboard/scripts/publish_dashboard.py unpublish \
    --publication-id vxgbu3
```

### Sortie

JSON sur stdout. Exemple `publish` :

```json
{
  "publication_id": "vxgbu3",
  "environment": "staging",
  "published_by": "alice@inclusion.gouv.fr",
  "published_at": "2026-05-29T10:42:00+00:00",
  "url": "https://staging.statistiques.inclusion.gouv.fr/dashboards/mon-tdb-vxgbu3"
}
```

`list` renvoie un tableau JSON dans le même format. `unpublish` renvoie `{"unpublished": "<id>"}`, `refresh` `{"refreshed": "<id>"}`.

## Variables d'environnement

Injectées automatiquement par `web/agents/cli.py` :

- `AUTOMETA_USER_EMAIL` — email de l'utilisateur qui publie (`published_by` dans la ligne DB).

Les variables `PUBLIC_DASHBOARDS_BUCKET_*` et `PUBLIC_DASHBOARDS_URL_*` doivent être configurées dans l'environnement Scalingo. En dev local sans RustFS public, `publish` échouera au push vers le bucket public — c'est attendu.

## Codes de retour

- `0` — succès, JSON sur stdout.
- `1` — `PublicationBlocked` (TDB inconnu, archivé, utilise l'API query, snapshot vide), `publication_id` introuvable / déjà dépubliée, ou rafraîchissement en pause ou en échec.
- `2` — `AUTOMETA_USER_EMAIL` manquant (bug d'intégration), ou argument invalide.
