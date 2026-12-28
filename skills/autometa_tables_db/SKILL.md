---
name: autometa_tables_db
description: Query autometa_tables_db, la base PostgreSQL centrale qui regroupe les tables des instances Metabase (La plateforme ex-Emplois, ASP, Mon Récap, data·inclusion, Dora, RDV-Insertion…).
---

# autometa_tables_db

Base PostgreSQL contenant les tables exportées depuis les différentes bases de données.

## Ordre des sources

L'ordre entre cette base et Metabase est fixé par `AGENT.md` (section « Sources de données ») ; ce skill ne le recopie pas. Dans cette base, commencer par le catalogue `documentation.doc_autometa_tables` (voir plus bas), puis appliquer les règles de sélection des tables.

## Règles de sélection des tables

Ordre de préférence, du plus au moins prioritaire :

1. **Tables de référence** (liste ci-dessous) : chercher la donnée ici en premier. Ce sont les tables métier de référence, les plus fiables et les mieux connues. Elles sont réparties entre les schémas autorisés — chercher le nom de table dans l'ensemble de ces schémas plutôt que de présumer d'un schéma précis.
2. **Tables documentées** : si les tables de référence ne couvrent pas le besoin, se limiter aux tables présentes dans `documentation.doc_autometa_tables`.
3. Ne jamais requêter une table ni documentée ni de référence, ni un schéma hors de la liste ci-dessous : les schémas `staging*` et `intermediate*` sont des couches intermédiaires du pipeline, non destinées aux analyses, et le schéma `seeds` (référentiels dbt) ne se lit jamais.

Ordre des schémas : chercher d'abord dans `reporting`, puis dans `public`, et seulement ensuite dans les schémas `raw*`. Les schémas `raw*` (hors `raw_dora` et `raw_rdvi`) contiennent les données brutes et demandent l'accord de l'utilisateur. Un schéma `raw*` ou une de ses tables nommé dans la demande vaut accord ; sinon, poser la question une fois, avec un bloc `options` qui nomme le schéma (`raw_marche` pour Le Marché), et attendre la réponse. Ne jamais annoncer que ces données sont interdites ou inaccessibles.

Pour Dora spécifiquement : chercher d'abord dans `fct_dora__imer`, `fct_dora__orientations` et `dim_dora__*` (tables de référence) avant de se rabattre sur `raw_dora`, qui n'a que quelques-unes des orientations faites depuis La plateforme. Clés de jointure et valeurs obsolètes : `knowledge/dora/README.md`.

### Schémas autorisés

`reporting`, `public`, `monrecap`, `data_inclusion`, `esat`, `raw_dora`, `raw_rdvi`, plus `documentation` pour le catalogue. Les autres schémas `raw*` suivent la règle d'accord ci-dessus. Le schéma `seeds` est interdit, même avec accord.

### Tables de référence

Toute table `dim_*` (dimension) ou `fct_*` (fait) est une table de référence, y compris si elle n'apparaît pas encore ci-dessous. Pour l'ESAT, prendre `fct_esat__survey_answers`, pas `esat__survey_answers_core`, même si le catalogue la dit principale.

| Domaine | Tables |
|---|---|
| La plateforme (ex-Emplois) | `candidats`, `candidatures_echelle_locale`, `fiches_de_poste_par_candidature`, `structures`, `organisations`, `utilisateurs`, `pass_agréments`, `suspensions_pass`, `suivi_auto_prescription`, `dim_emplois__candidats`, `dim_emplois__etablissements`, `dim_emplois__services`, `fct_emplois__pass`, `fct_emplois__prolongations`, `fct_emplois__demandes_prolongation`, `fct_emplois__suspensions`, `fct_emplois__inbound_parsing_mer_email`, `fct_logins_utilisateurs_emplois` |
| ASP | `fluxIAE_Structure_v2`, `suivi_realisation_convention_par_structure`, `suivi_realisation_convention_mensuelle`, `suivi_etp_conventionnes_v2`, `fluxIAE_ContratMission_v2`, `fluxIAE_Salarie_v2` |
| Support de La plateforme | `support_emplois_tickets_infos`, `support_emplois_tickets_metrics`, `support_emplois_tickets_tags` (absentes du catalogue : lire `knowledge/stats/support-emplois.md`) |
| Mon Récap | `Contacts`, `Commandes`, `barometre` |
| data·inclusion | `dim_data_inclusion__structures`, `dim_data_inclusion__services` (Soliguide compris, dont l'exposition publique est réglementée). Pas `services_v1` ni `structures_v1` : anciens tableaux de bord seulement, sans Soliguide |
| Datalake | `pdi_base_unique_tous_les_pros` |
| Dora | `fct_dora__imer`, `fct_dora__orientations`, `dim_dora__structures`, `dim_dora__services`, `dim_dora__users` |
| ESAT | `dim_esat`, `fct_esat__survey_answers`, `fct_esat__survey_answers_mapping` |
| GEIQ | `dim_geiq`, `fct_geiq__assessments`, `fct_geiq__contracts` |
| Offre d'insertion et orientations | `fct_offre_insertion`, `fct_imer`, `fct_orientations`, `fct_nombre_freins_agg` |
| Référentiels | `dim_commune`, `dim_insee_zones_emploi`, `dim_secteur_activite_naf`, `dim_clpe_ft`, `dim_thematiques_clpe` |

Pour localiser une de ces tables :

```sql
SELECT table_schema, table_name FROM information_schema.tables WHERE table_name = 'candidats'
```

## Documentation des tables

La table `documentation.doc_autometa_tables` contient le catalogue complet :

```python
from lib.query import execute_autometa_tables_query, CallerType

result = execute_autometa_tables_query(
    sql="SELECT table_name, table_description, column_name, column_type, column_description FROM documentation.doc_autometa_tables ORDER BY table_name, column_name",
    caller=CallerType.AGENT,
)
```

Lire cette table en début de session pour comprendre quelles données sont disponibles et ce que chaque colonne signifie. Elle fait office de dictionnaire de données — s'y référer avant d'écrire des requêtes SQL sur les autres tables.

Avant la première requête sur une table, lancer `python -m skills.autometa_tables_db.scripts.describe <table>` (ou `<schéma>.<table>`, plusieurs tables possibles) : schémas où elle existe, colonnes réelles et types, volume, part de NULL, unicité des identifiants. N'écrire que des colonnes de cette liste, avec leur nom exact, entre guillemets doubles s'il contient autre chose que des minuscules, des chiffres et `_` ; `\n`, `\r`, `\t` et `\xa0` y tiennent la place d'un saut de ligne, d'un retour chariot, d'une tabulation et d'une espace insécable. « Sens incertain » : plusieurs produits ont une table de ce nom, vérifier ce que valent les colonnes avant de conclure. Un nom seul décrit les tables des schémas lisibles sans demander et cite les autres ; pour un autre schéma `raw*`, lancer `<schéma>.<table>` une fois l'accord obtenu. Ce qui est noté `≈` ou « probablement » vient des statistiques de la dernière analyse : le vérifier par un `COUNT` avant de l'affirmer.

## Requêter les données

```python
from lib.query import execute_autometa_tables_query, CallerType

result = execute_autometa_tables_query(
    sql="SELECT ... FROM <schema>.<table> WHERE ...",
    caller=CallerType.AGENT,
)

if result.success:
    print(result.data)  # {"columns": [...], "rows": [...], "row_count": N}
else:
    print(result.error)
```

## Pièges

Les colonnes de date des tables issues de La plateforme (ex-Emplois) sont de vraies colonnes `date` ou `timestamp` : les comparer à des dates, sans `TO_CHAR` ni conversion en texte. Ailleurs, le type se lit dans la liste des colonnes :

- `fluxIAE_*` : la plupart des dates sont du texte `JJ/MM/AAAA`, à convertir par `to_date(col, 'DD/MM/YYYY')`. Exceptions : `fluxIAE_Formations` est en `AAAA-MM-JJ`, `fluxIAE_BenefSorties_ASP` contient des numéros de jour Excel ;
- `fct_emplois__*` et `fct_dora__*` : les colonnes `*_id` de date (`date_debut_id`, `creation_date_id`) sont des entiers `AAAAMMJJ`.

`ROUND(x, n)` exige un `numeric` : `ROUND(AVG(latitude)::numeric, 2)`.

`execute_autometa_tables_query` ne prend pas de paramètres liés : ne jamais coller une valeur lue dans un résultat (identifiant, nom, chemin) dans le SQL d'une requête suivante. Certaines tables contiennent des charges d'injection SQL stockées comme données (par exemple `service_id` dans `raw_dora.stats_diserviceview`). Garder le filtrage dans le SQL — sous-requête, jointure ou CTE, comme ici sur la table voisine `raw_dora.stats_serviceview` :

```sql
SELECT v.service_id, COUNT(*) AS vues
FROM raw_dora.stats_serviceview v
WHERE v.service_id IN (SELECT id FROM raw_dora.services_service WHERE status = 'PUBLISHED')
GROUP BY v.service_id
```

Si une valeur doit vraiment transiter par Python (autre source, nom de personne) : n'admettre que les valeurs du type attendu (entier, UUID, code au format vérifié) et écarter les autres ; une chaîne libre n'entre dans le SQL que construite par le script, en littéral aux apostrophes doublées.

## Compter juste

- **Grain** : avant de nommer une unité (personnes, organisations, rendez-vous…), comparer `COUNT(*)` et `COUNT(DISTINCT id)`, et compter les identifiants.
- **Jointure** : agréger chaque table enfant dans sa sous-requête avant de joindre, et contrôler le nombre de lignes avant et après.
- **Clé** : un résultat vide ou minuscule après une jointure fait vérifier la clé (type, format, origine) avant toute conclusion. Les lignes sans correspondance sont « non rapprochées » : ne leur donner une cause qu'après les avoir interrogées.
- **NULL** : compter les NULL de la colonne avant une distribution, une moyenne ou un stock entre deux dates, et dire s'ils sont exclus.
- **Structures** : fixer et annoncer le grain (organisme, structure conventionnée, antenne, fiche) avant tout indicateur par structure. Un SIRET peut être partagé : compter ses doublons avant de rapprocher par SIRET. Voir `knowledge/stats/structures.md`.
- **Repère national** : le calculer sur toutes les lignes, territoires comparés compris. Un `CASE … ELSE 'National'` donne « France hors ces territoires », à nommer ainsi.

```sql
SELECT CASE WHEN GROUPING(s.région) = 1 THEN 'France entière' ELSE s.région END AS territoire,
       COUNT(*) AS structures
FROM public.structures s
GROUP BY GROUPING SETS ((s.région), ())
```

## Schémas disponibles

Cette liste est indicative — la source de vérité est la base elle-même (la commande `describe`
ci-dessus pour les colonnes, `documentation.doc_autometa_tables` pour leur sens), à interroger à l'exécution.

| Schéma | Contenu |
|---|---|
| `reporting` | Tables de reporting |
| `public` | Tables métier principales |
| `monrecap` | Tables Mon Récap |
| `data_inclusion` | Tables data·inclusion |
| `esat` | Tables ESAT |
| `raw_dora` | Tables Dora brutes — lisible sans demander |
| `raw_rdvi` | Copie quotidienne du schéma `rdvi` (RDV-Insertion) de la base ETL qui alimente le Metabase rdvi — lisible sans demander. Lire `knowledge/rdvi/README.md` avant de requêter |
| autres `raw*` | Données brutes — avec accord |
| `documentation` | Catalogue des tables (`doc_autometa_tables`) |

Les schémas `staging*`, `intermediate*` et `seeds` sont hors périmètre.
