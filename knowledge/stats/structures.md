---
source: autometa_tables_db
verifie_le: 2026-12-24
---
# Structures d'insertion

Structures d'insertion par l'activité économique (SIAE) et autres employeurs inscrits sur La plateforme de l'inclusion (ex-Emplois).

## Source de données

Table : `public.structures`, une ligne par fiche employeur de La plateforme. Les fiches dont la convention ASP est inactive en sont exclues : ne jamais présenter ces totaux comme toutes les SIAE, anciennes comprises (environ 1 240 fiches de `raw_emplois` y manquaient au 24/12/2026).

Depuis les candidatures, les utilisateurs ou les PASS, joindre en `LEFT JOIN` et compter les lignes sans correspondance : un `JOIN` perd celles des fiches exclues.

## Choisir le grain

Une fiche n'est pas une structure juridique. `source` dit ce qu'on compte ; toujours l'annoncer :

- `Export ASP` : SIAE venues de l'export de l'ASP ;
- `Utilisateur (Antenne)` : antennes créées par un employeur, sans existence juridique, rattachées à une SIAE de l'export ASP ou à un GEIQ ;
- `Export GEIQ`, `Utilisateur (OPCS)`, `Staff Itou (OPCS)`, `Staff Itou` : hors ASP.

**SIRET partagés** : un même SIRET porte plusieurs fiches de types différents (240 SIRET pour 483 fiches au 24/12/2026). Un rapprochement par SIRET seul multiplie les lignes : ajouter le `type`, ou ramener d'abord à une ligne par SIRET.

**Convention** : `structure_conventionnee` vaut `Oui` (convention ASP active) ou `Sans convention` (GEIQ, OPCS…).

`active` (1 ou 0) dit seulement qu'un membre s'est connecté dans les 7 jours avant l'export. Ne pas s'en servir pour compter des SIAE actives ou conventionnées.

## Types

| Type | Nom complet | Fiches | dont antennes |
|-----------|-------------|----------:|----------:|
| ACI | Atelier et chantier d'insertion | 2 654 | 602 |
| EI | Entreprise d'insertion | 1 289 | 162 |
| AI | Association intermédiaire | 885 | 295 |
| ETTI | Entreprise de travail temporaire d'insertion | 708 | 238 |
| GEIQ | Groupement d'employeurs pour l'insertion et la qualification | 375 | 92 |
| OPCS | Organisation porteuse de la clause sociale | 126 | 0 |
| EITI | Entreprise d'insertion par le travail indépendant | 74 | 8 |

Au 24/12/2026, hors fiches à convention inactive.

```sql
-- SIAE par type, hors antennes
SELECT type, COUNT(*) AS fiches, COUNT(*) FILTER (WHERE structure_conventionnee = 'Oui') AS conventionnees
FROM public.structures
WHERE source = 'Export ASP'
GROUP BY type ORDER BY fiches DESC;
```

`latitude` et `longitude` sont remplies pour 99 % des fiches.

## Autres structures

Pour toute l'offre d'insertion (France Travail, missions locales, CCAS…) : `public.dim_data_inclusion__structures`, une ligne par structure dédupliquée. `data_inclusion.structures_v0` est figée depuis janvier 2026.

## Liens

- [Analyse géospatiale](../metabase/README.md#analyses-géospatiales-lourdes)
