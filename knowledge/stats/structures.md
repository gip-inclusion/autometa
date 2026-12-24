---
source: autometa_tables_db
verifie_le: 2026-12-24
---
# Structures d'insertion

Structures d'insertion par l'activité économique (SIAE) et autres employeurs inscrits sur La plateforme de l'inclusion (ex-Emplois).

## Source de données

Table : `public.structures`, une ligne par fiche employeur de La plateforme. Elle ne les contient pas toutes : environ 1 240 SIAE et antennes présentes dans `raw_emplois` y manquent au 24/12/2026, selon un critère non établi.

## Choisir le grain

Une fiche n'est pas une structure juridique. `source` dit ce qu'on compte ; toujours l'annoncer :

- `Export ASP` : SIAE venues de l'export de l'ASP, actives ou non ;
- `Utilisateur (Antenne)` : antennes créées par un employeur, sans existence juridique, rattachées à une SIAE de l'export ASP ou à un GEIQ ;
- `Export GEIQ`, `Utilisateur (OPCS)`, `Staff Itou (OPCS)`, `Staff Itou` : hors ASP.

**SIRET partagés** : un même SIRET porte plusieurs fiches de types différents (240 SIRET pour 483 fiches au 24/12/2026). Un rapprochement par SIRET seul multiplie les lignes : ajouter le `type`, ou ramener d'abord à une ligne par SIRET.

`active` (1 ou 0) dit si la fiche est active sur La plateforme ; `structure_conventionnee = 'Oui'` ne le garantit pas.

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

Au 24/12/2026, actives et inactives.

```sql
-- SIAE par type, hors antennes ; `fiches` compte aussi les inactives, les conventions en cours se lisent dans `actives`
SELECT type, COUNT(*) AS fiches, COUNT(*) FILTER (WHERE active = 1) AS actives
FROM public.structures
WHERE source = 'Export ASP'
GROUP BY type ORDER BY fiches DESC;
```

`latitude` et `longitude` sont remplies pour 99 % des fiches.

## Autres structures

Pour toute l'offre d'insertion (France Travail, missions locales, CCAS…) : `public.dim_data_inclusion__structures`, une ligne par structure dédupliquée. `data_inclusion.structures_v0` est figée depuis janvier 2026.

## Liens

- [Analyse géospatiale](../metabase/README.md#analyses-géospatiales-lourdes)
