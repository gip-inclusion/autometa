---
source: autometa_tables_db
verifie_le: 2026-12-24
---
# Utilisateurs (les pros)

Les utilisateurs professionnels des services de la PDI :
employeurs, prescripteurs, inspecteurs du travail.

**Les candidats (demandeurs d'emploi) ne sont pas dans cette table** — voir [candidats.md](candidats.md).

## Source principale

**Table :** `public.utilisateurs` (`autometa_tables_db`)
**Volumétrie :** ~92 000 comptes pour ~106 000 lignes : **une ligne par rattachement** (structure, organisation ou institution), jusqu'à plusieurs centaines pour un même compte. Compter `COUNT(DISTINCT id)` et dédupliquer par `id` avant toute jointure, sinon les lignes jointes (candidatures, orientations…) sont multipliées. Contrôler le total brut contre le total après jointure.
**Scope :** Utilisateurs pros de La plateforme (ex-Emplois) exclusivement (mais les plus nombreux de la PDI).

### Colonnes clés

| Colonne | Description |
|---------|-------------|
| `id` | Identifiant du compte, répété sur chacune de ses lignes de rattachement. Égal à `@usr.id` dans les logs Datadog |
| `email` | Email |
| `type` | Vaut `professional` pour tous les comptes : ne distingue plus employeurs et prescripteurs. Le profil se lit au rattachement (voir ci-dessous) |
| `prenom`, `nom` | Identité |
| `dernière_connexion` | Date de la **dernière** connexion, écrasée à chaque nouvelle : la grouper par semaine ou par mois ne donne pas une activité passée. Pour l'historique, `fct_logins_utilisateurs_emplois` (depuis le 20/05/2026, une ligne par nouvelle connexion constatée à un chargement, comptes supprimés retirés ; filtrer `last_login >= '2026-05-20'` pour une activité) ou Matomo |
| `id_structure` | FK → `structures` (employeurs) |
| `id_organisation` | FK → `organisations` (prescripteurs et orienteurs) |
| `id_institution` | FK → `institutions` (prescripteurs institutionnels) |

### Requêtes courantes

```sql
-- Utilisateurs actifs (connectés dans les 30 derniers jours), par rattachement
SELECT CASE WHEN id_structure IS NOT NULL THEN 'employeur'
            WHEN id_organisation IS NOT NULL THEN 'prescripteur ou orienteur'
            WHEN id_institution IS NOT NULL THEN 'institution'
            ELSE 'sans rattachement' END AS profil,
       COUNT(DISTINCT id) AS nb
FROM public.utilisateurs
WHERE dernière_connexion >= CURRENT_DATE - INTERVAL '30 days'
GROUP BY 1 ORDER BY nb DESC;
```

> **Attention — « actif » ≠ « connecté ».** Ci-dessus, `actifs` = ≥1 connexion sur la période. Le [glossaire AARRI](../bizdev/glossaire.md) **déclasse ce proxy** : un utilisateur actif a réalisé **≥1 acte métier** sur le mois. Pour toute analyse de rétention/adoption, compter les actes métiers, pas les connexions.

### Jointures par rattachement

Chaque ligne porte au plus un rattachement. Prescripteur habilité ou orienteur : selon `organisations.habilitée`.

| Profil | Table à joindre | Clé |
|------|-----------------|-----|
| Employeur | `structures` | `id_structure = structures.id` |
| Prescripteur ou orienteur | `organisations` | `id_organisation = organisations.id` |
| Institution (inspection, DDETS, DGEFP…) | `raw_emplois.institutions` (schéma brut : accord requis) | `id_institution = institutions.id` |

## Analyses géographiques

Le département se lit au rattachement ; un compte à plusieurs rattachements compte dans chacun de leurs départements, et la ligne sans département réunit les comptes sans rattachement, ceux des institutions et ceux dont la fiche manque dans `structures`.

```sql
-- Utilisateurs par département
SELECT COALESCE(s.nom_département, o.nom_département) AS departement, COUNT(DISTINCT u.id) AS nb
FROM public.utilisateurs u
LEFT JOIN public.structures s ON s.id = u.id_structure
LEFT JOIN public.organisations o ON o.id = u.id_organisation
GROUP BY 1 ORDER BY nb DESC;
```

## Données cross-produits

Pour les questions impliquant **plusieurs services** (utilisateurs communs La plateforme/Dora,
présence multi-services, etc.) : `public.pdi_base_unique_tous_les_pros`, dans `autometa_tables_db`.
Une ligne par utilisateur, produit et rattachement : compter des personnes par `COUNT(DISTINCT email)`.
`id` n'identifie un utilisateur qu'avec `source`.

| Colonne | Équivalent dans `utilisateurs` |
|------------------|------------------|
| `email` | `email` |
| `date_derniere_connexion` | `dernière_connexion` |
| `source` | (`Les emplois`) |

Dashboard datalake utile : **Dashboard 24** — Utilisateurs Communs Emplois - Dora.
