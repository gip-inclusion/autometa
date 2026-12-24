---
source: autometa_tables_db
verifie_le: 2026-12-24
---
# Prescripteurs habilités

## Source

Table : `public.taux_transformation_prescripteurs`
Une ligne par candidat. Colonnes clés : `sous_type_auteur_diagnostic` (`Prescripteur FT`, `Prescripteur ODC`… : filtrer sur `'ODC'` ne renvoie rien), `type_auteur_diagnostic_detaille` (libellé)

## Requête

```sql
SELECT sous_type_auteur_diagnostic, COUNT(DISTINCT id_candidat) as n
FROM public.taux_transformation_prescripteurs
WHERE date_diagnostic >= 'YYYY-01-01' AND date_diagnostic < 'YYYY+1-01-01'
GROUP BY 1 ORDER BY n DESC
```

## Baseline (diagnostics de décembre 2025 à novembre 2026)

| Prescripteur | Candidats | % |
|--------------|----------:|--:|
| FT (France Travail) | ~146 000 | 58% |
| ML (Missions locales) | ~39 000 | 15% |
| DEPT (Service social du département) | ~16 000 | 6% |
| PLIE | ~12 000 | 5% |
| ODC (Organisation délégataire d'un conseil départemental) | ~11 000 | 4% |
| CAP_EMPLOI | ~5 600 | 2% |

33 types au total.

## Cards Metabase

- 7059 : candidats accompagnés par prescripteurs habilités
- 7084 : candidats acceptés en IAE sur 3 derniers mois
