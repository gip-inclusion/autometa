---
source: autometa_tables_db
verifie_le: 2026-12-24
---
# PASS IAE

## Source

- `public.fct_emplois__pass` : une ligne par PASS IAE ou ancien agrément Pôle emploi ; filtrer `type_pass = 'PASS IAE'` pour les seuls PASS. Contient `statut_pass` (`Actif`, `Suspendu`, `Expiré`, `À venir`), suspensions, prolongations et demandes. Un PASS suspendu compte comme valide (`is_pass_valide`) mais pas comme actif (`is_pass_actif`). Dates en entiers `AAAAMMJJ` (`date_fin_id`).
- `public.pass_agrements_valides` : les PASS et agréments, expirés compris malgré son nom ; dates réelles (`date_début`, `date_fin`), `id_candidat`, `type_structure`.
- `fct_emplois__suspensions`, `fct_emplois__prolongations`, `fct_emplois__demandes_prolongation` : une ligne par suspension, prolongation accordée, demande. Un PASS peut en avoir plusieurs.

Ces tables ne contiennent que les PASS et agréments encore présents dans La plateforme : la [purge RGPD](candidats.md#évolution-historique-volume) supprime ceux des candidats anonymisés. Un nombre de PASS délivrés ou expirés par an est donc sous-compté pour les années anciennes : ne pas en tirer une hausse.

## Expirations par mois

```sql
SELECT TO_CHAR(date_fin, 'YYYY-MM') as mois, COUNT(*) as n
FROM public.pass_agrements_valides
WHERE date_fin >= 'YYYY-MM-01' AND date_fin < 'YYYY-MM-01'::date + INTERVAL '1 month'
GROUP BY 1 ORDER BY 1
```

Au 24/12/2026 : 7 000 à 18 000 par mois de décembre 2026 à novembre 2027. Chaque suspension ou prolongation repousse `date_fin` : ces chiffres bougent.

## Règles de La plateforme

Code : `itou/approvals/models.py` (`gip-inclusion/les-emplois`), lu le 24/12/2026.

**Durée** : 2 ans, puis délai de carence de 2 ans après la fin, sauf nouveau PASS obtenu par un prescripteur habilité.

**Prolongation** — de 12 mois avant la fin du PASS à 6 mois après. Impossible si le PASS est suspendu, si une demande est en attente ou si le candidat a un PASS plus récent. Le support peut lever par dérogation la seule limite des 6 mois.

| Motif | Durée par demande | Cumul | Accord d'un prescripteur habilité |
|---|---|---|---|
| CDI, plus de 57 ans | 10 ans | — | non |
| Fin d'une formation | 12 mois | jusqu'à la fin de la formation | non |
| RQTH | 12 mois | 3 ans | oui |
| 50 ans et plus | 12 mois | 5 ans | oui |
| Difficultés particulièrement importantes (AI et ACI seulement) | 12 mois | 3 ans | oui |

Le cumul compte toutes les prolongations déjà accordées sur le PASS, tous motifs confondus : après 12 mois pour une formation, une demande RQTH n'a plus que 2 ans, pas 3.

« Contexte sanitaire » n'est plus utilisable depuis le 1er décembre 2021.

**Suspension** — par la SIAE qui a fait la dernière embauche ou par un prescripteur France Travail habilité, sans contrôle a posteriori ; PASS en cours et non déjà suspendu. 36 mois au plus, nombre illimité, début au plus 365 jours en arrière. Motifs proposés : contrat suspendu depuis plus de 15 jours, rompu ou terminé, accord du CTA, contrat passerelle (ACI et EI). La fin du PASS est repoussée d'autant.
