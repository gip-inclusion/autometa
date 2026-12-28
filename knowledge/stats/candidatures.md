---
source: autometa_tables_db
verifie_le: 2026-12-24
---
# Candidatures — La plateforme de l'inclusion (ex-Emplois)

Table de référence pour toutes les analyses sur les candidatures de La plateforme.

**Table :** `public.candidatures_echelle_locale` (`autometa_tables_db`)
**Volumétrie :** ~2,9 millions de lignes, une par candidature
**Mise à jour :** quotidienne

⚠️ **Il y manque des candidatures passées** :

- celles envoyées à un employeur qui n'est plus actif au jour de l'export : quand la convention d'une SIAE prend fin, toutes ses candidatures sortent de la table. Les EA et EATT ne comptent plus comme actives depuis le 11/05/2026 ;
- celles des candidats anonymisés par la [purge RGPD](candidats.md#évolution-historique-volume).

Un volume passé ne couvre donc que les employeurs actifs au jour de l'export : le dire, et ne pas présenter une évolution comme une tendance sans cette réserve.

## Champ clé : `état`

Le champ `état` indique l'avancement du traitement par l'employeur destinataire, au jour de l'export : une candidature peut encore changer d'état.

⚠️ **Seuls certains états envoient un retour au candidat :**

| État | Retour au candidat |
|------|--------------------|
| `Nouvelle candidature` | ❌ Non |
| `Candidature en attente` | ❌ Non |
| `Candidature à l'étude` | ❌ Non |
| `Candidature acceptée` | ✅ Oui |
| `Candidature refusée` | ✅ Oui |
| `Embauché ailleurs` | ✅ Oui |
| `Embauche annulée` | ✅ Oui |
| `Vivier de candidatures` | ✅ Oui |
| `Action préalable à l’embauche` | ✅ Oui |

L'apostrophe de `Action préalable à l’embauche` est typographique, celle de `Candidature à l'étude` est droite.

- **Acceptée** : `état = 'Candidature acceptée'`. Une embauche annulée ensuite passe à `Embauche annulée` et n'y est plus.
- **Refus automatique** : `candidature_refusée_automatiquement = 1` (motif `Refus automatique`), posé par La plateforme après 60 jours sans mise à jour d'une candidature nouvelle ou à l'étude. Le motif reste si l'état change ensuite : des milliers de ces candidatures sont `Candidature acceptée`. Pour compter des refus, ajouter `état = 'Candidature refusée'`.
- Un refus automatique n'est pas une réponse de l'employeur : dire s'il est compté dans un taux de réponse.
- Garder les mêmes listes d'états dans toute une analyse, et les écrire dans la réponse.

Pour les taux de réponse, voir [knowledge/README.md](../README.md) : utiliser une fenêtre
fixe (ex : réponse dans les 30 jours) et exclure les candidatures trop récentes.

## Colonnes principales

### Identifiants et dates

| Colonne | Description |
|---------|-------------|
| `id` | Identifiant unique (uuid) |
| `date_candidature` | Date de dépôt de la candidature |
| `date_traitement` | Date de traitement par l'employeur |
| `date_embauche` | Date d'embauche (si acceptée) |
| `date_début_contrat` | Date de début de contrat |

### Délais

| Colonne | Description |
|---------|-------------|
| `délai_prise_en_compte` | Délai entre dépôt et première prise en compte |
| `délai_de_réponse` | Délai entre dépôt et réponse finale |
| `temps_de_reponse` | Délai de réponse en jours (numérique) |
| `temps_de_prise_en_compte` | Délai de prise en compte en jours (numérique) |
| `temps_de_reponse_intervalle` | Tranche de délai (ex : "< 7 jours") |

**Réactivité des employeurs** : exclure les candidatures d'`origine = 'Employeur'` (auto-prescriptions, déposées par la structure pour elle-même) de tout indicateur de délai ou de taux de réponse. Elles sont acceptées en moins de 15 jours dans ~99 % des cas et gonflent les taux, surtout pour les ETTI et les AI. `Employeur orienteur` est une autre origine et reste dans le calcul.

### Structure employeuse

| Colonne | Description |
|---------|-------------|
| `id_structure` | FK vers `public.structures` |
| `nom_structure` | Nom de la structure |
| `type_structure` | Type de SIAE (ACI, EI, AI, ETTI, GEIQ...) |
| `département_structure` | Département de la structure |
| `zone_emploi` | Zone d'emploi |
| `epci` | EPCI |
| `bassin_emploi_structure` | Bassin d'emploi |

### Prescripteur

| Colonne | Description |
|---------|-------------|
| `id_org_prescripteur` | FK vers `public.organisations` |
| `nom_org_prescripteur` | Nom de l'organisation prescriptrice |
| `type_org_prescripteur` | Type d'organisation prescriptrice |

### Candidat

| Colonne | Description |
|---------|-------------|
| `id_candidat` | FK vers `public.candidats` |
| `hash_nir` | NIR anonymisé |
| `tranche_age` | Tranche d'âge |
| `genre_candidat` | Genre |
| `auteur_diag_candidat` | Auteur du diagnostic |

### Contexte

| Colonne | Description |
|---------|-------------|
| `origine` | Origine de la candidature |
| `origine_détaillée` | Origine détaillée |
| `motif_de_refus` | Motif de refus ; peut rester rempli après un changement d'état |
| `mode_attribution_pass_iae` | Mode d'attribution du PASS IAE |

## Jointures

Cette table est dénormalisée : la plupart des analyses n'ont pas besoin de jointures supplémentaires.

```sql
-- Taux de réponse à 30 jours par mois (comparable dans le temps)
SELECT
    DATE_TRUNC('month', date_candidature) AS mois,
    COUNT(*) AS nb_candidatures,
    COUNT(*) FILTER (
        WHERE état NOT IN ('Nouvelle candidature', 'Candidature en attente', 'Candidature à l''étude')
        AND temps_de_reponse <= 30
    ) AS nb_reponses_30j,
    ROUND(
        COUNT(*) FILTER (
            WHERE état NOT IN ('Nouvelle candidature', 'Candidature en attente', 'Candidature à l''étude')
            AND temps_de_reponse <= 30
        ) * 100.0 / COUNT(*), 1
    ) AS taux_reponse_30j
FROM public.candidatures_echelle_locale
WHERE date_candidature < CURRENT_DATE - INTERVAL '30 days'  -- exclure les récentes
GROUP BY 1
ORDER BY 1 DESC;

-- Candidatures par type de structure, dernier mois complet
SELECT
    type_structure,
    COUNT(*) AS nb_candidatures,
    COUNT(*) FILTER (WHERE état = 'Candidature acceptée') AS nb_acceptees,
    ROUND(
        COUNT(*) FILTER (WHERE état = 'Candidature acceptée') * 100.0 / COUNT(*), 1
    ) AS taux_acceptation
FROM public.candidatures_echelle_locale
WHERE DATE_TRUNC('month', date_candidature) = DATE_TRUNC('month', CURRENT_DATE - INTERVAL '1 month')
GROUP BY type_structure
ORDER BY nb_candidatures DESC;
```

## Attention : date de référence

Selon l'analyse, choisir la bonne date de référence :

| Objectif | Date à utiliser |
|----------|-----------------|
| Activité des candidats | `date_candidature` |
| Résultats effectifs | `date_embauche` ou `date_traitement` |
| Délais de traitement | `date_candidature` + `temps_de_reponse` |

L'écart entre `date_candidature` et `date_embauche` peut dépasser 30 jours.
Voir [knowledge/README.md](../README.md).
