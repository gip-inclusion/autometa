---
source: aucune
verifie_le: 2026-09-23
---
# Base de connaissances

Ces documents constituent la mémoire de l'agent Autometa. Ils sont lus avant chaque requête pour contextualiser les réponses.

## Quand sont-ils utilisés ?

1. **Avant chaque requête** : l'agent lit le fichier du site concerné (ex: `sites/plateforme-ex-emplois.md`) pour connaître les dimensions, segments et événements disponibles.

2. **Pour les requêtes API** : l'agent consulte `matomo/` ou `metabase/` pour la syntaxe exacte des méthodes.

3. **Pour les analyses thématiques** : l'agent lit `stats/` pour comprendre le contexte métier (candidats, prescripteurs, etc.).

## Structure des dossiers

### `sites/`
Un fichier par site web. Contient :
- ID du site et URL
- Dimensions personnalisées (UserKind, département, etc.)
- Segments sauvegardés (pré-archivés, rapides)
- Événements trackés
- Baselines de trafic

**Fichiers** : `plateforme-ex-emplois.md`, `dora.md`, `marche.md`, `communaute.md`, `pilotage.md`, `site-institutionnel.md`, `rdv-insertion.md`, `mon-recap.md`

### `matomo/`
Documentation technique de l'API Matomo :
- `README.md` : vue d'ensemble et méthodes principales
- `core-modules.md` : VisitsSummary, Actions, Events, Referrers
- `heatmaps.md` : HeatmapSessionRecording (premium)
- `funnels.md` : Funnels (premium)
- `cohorts.md` : Cohorts (premium)

### `metabase/`
Documentation de l'API Metabase :
- `README.md` : authentification, endpoints, tables de référence (l'inventaire des cartes est dans `data/cache/metabase/`)

### `stats/`
Contexte métier et données Metabase :
- `actes-metier.md` : actes métier par service
- `candidats.md`, `candidatures.md`, `prescribers.md`, `pass-iae.md`, `structures.md`, `users.md` : thématiques IAE
- `clpe.md`, `nexus.md`, `support-emplois.md` : CLPE, Nexus, support utilisateurs

### `notion/`
Intégration Notion (API, authentification, fonctionnalités) :
- `_index.md` : endpoints, config, publication de rapports

### `growth/`
Connaissance de l'équipe growth pour écrire aux professionnels :
- `ecrire-aux-professionnels.md` : ton, noms, cibles, mots du métier, application, constats, tournures à retirer

### `webinaires/`
Données de participation aux webinaires (Livestorm historique + Grist actuel) :
- `_index.md` : modèle de données, sources, requêtes, champs personnalisés, limites

## Règles d'édition

1. **Pas de prose** : phrases courtes, listes, tableaux. L'agent doit trouver l'info vite.

2. **Exemples concrets** : inclure des appels API testés avec leurs résultats.

3. **En-tête obligatoire** : chaque fiche commence par un en-tête qui dit la source décrite et la date de la dernière vérification :

   ```yaml
   ---
   source: metabase:dora        # ou une liste ; `aucune` pour une fiche transverse
   verifie_le: 2026-10-12       # date où le contenu a été confronté à la source
   ---
   ```

   `source` fixe le périmètre de la fiche : une table de `public_intermediate` est légitime dans une fiche `metabase:dora`, pas dans une fiche `autometa_tables_db`. Une fiche vérifiée il y a plus de six mois est signalée par `make test`.

4. **Ne rien recopier** : les règles de choix des sources, le tableau des sites et les dépôts GitHub vivent dans `AGENT.md` ; le choix des tables d'`autometa_tables_db` dans son skill. Y renvoyer.

5. **Vérifié à chaque PR** (`lib/knowledge_lint.py`, `make test`) : chemins, modules et fonctions cités ; sites conformes au tableau de `AGENT.md` ; règles non recopiées ; affirmations réfutées (`refutations.yaml`) ; tables et colonnes des blocs SQL contre l'instantané du catalogue de la source (`catalog/`), quand il existe.

   **Instantanés du catalogue** (`catalog/`) : un fichier par source de type base, la liste de ses tables et colonnes réelles à une date (`extracted_at`). Quand le contrôle signale « table absente du catalogue » pour une table qui existe bien en base, ou qu'un instantané a plus de six mois, le régénérer puis committer le diff avec la PR :

   ```bash
   make catalog                          # toutes les sources (autometa_tables_db, metabase:dora)
   make catalog SOURCES=metabase:dora    # une seule ; appel direct : uv run python scripts/refresh_catalog.py metabase:dora
   ```

   Il faut les identifiants de la source dans `.env` (`AUTOMETA_TABLES_DATABASE_URL`, `METABASE_DORA_API_KEY`) ; une source injoignable est signalée et son instantané laissé tel quel. Les archives Metabase nouvellement apparues ne sont pas ajoutées aux tables documentées : leurs noms peuvent contenir des noms de personnes et le dépôt est public.

6. **Un sujet par fichier** : ne pas mélanger plusieurs sites ou modules.

7. **Markdown simple** : titres, listes, tableaux, blocs de code. Pas de HTML.

## Méthodologie d'analyse

Principes à respecter pour toutes les analyses de données, quelle que soit la source
(Metabase Stats, Metabase Datalake, Matomo, etc.).

### Données temporelles

#### Choix de la date de référence

Les événements métier ont souvent plusieurs dates associées. **Toujours clarifier
avec l'utilisateur quelle date utiliser** car les résultats peuvent différer significativement.

| Service | Dates possibles | Écart typique |
|---------|-----------------|---------------|
| La plateforme (candidatures) | Date candidature vs date embauche | 30+ jours |
| RDV-Insertion | Date de prise du RDV (`participations.created_at`) vs date du RDV (`rdvs.starts_at`) ; aucune date de présence n'est enregistrée | Variable |
| Marché | Date demande vs date mise en relation | Variable |

**Action :** Poser la question systématiquement avant toute analyse temporelle.

#### Comparabilité des taux dans le temps

Les taux basés sur des événements différés (réponse, embauche, conversion) sont **biaisés
par l'ancienneté** : les données anciennes ont eu plus de temps pour atteindre l'état final.

**Bonne pratique :** Utiliser une **fenêtre fixe** pour rendre les taux comparables.

Exemple : "Taux de candidatures validées **en moins de 30 jours**"
- ✅ Exclure les candidatures de moins de 30 jours (pas encore comparables)
- ✅ Appliquer la même fenêtre à toutes les périodes

```sql
-- Taux de validation à 30 jours (comparable dans le temps)
SELECT
    DATE_TRUNC('month', date_candidature) as mois,
    COUNT(*) FILTER (WHERE statut = 'validée'
                     AND date_validation - date_candidature <= 30) * 100.0
    / COUNT(*) as taux_validation_30j
FROM candidatures
WHERE date_candidature < CURRENT_DATE - INTERVAL '30 days'
GROUP BY 1
```

### Lire un modèle statistique

- Un odds ratio (OR) multiplie une **cote** (p / (1 − p)), pas une probabilité : OR = 2 fait passer une probabilité de 50 % à 67 %, pas à 100 %. Donner l'effet en probabilité à partir d'une base citée, sinon écrire « la cote est multipliée par ».
- Variable en logarithme népérien : l'effet d'un doublement est OR^ln(2) (OR^0,693), pas OR.
- Un coefficient décrit une association, toutes choses égales dans le modèle, pas une cause.

Exemple : « À autres variables égales, quand la taille de la structure double, la cote d'acceptation est multipliée par 1,3 (OR = 1,46 sur le logarithme ; 1,46^0,693 = 1,30). »

### Jointures et filtres multiples

#### Risque de confusion linguistique

Quand un utilisateur formule une requête avec des critères multiples, la formulation naturelle peut induire en erreur :

| Formulation utilisateur | Interprétation probable | Risque |
|------------------------|------------------------|--------|
| "Les candidats qui ont X **et** Y" | INNER JOIN (intersection) | L'utilisateur voulait peut-être une union |
| "Les candidats de X **et** de Y" | Ambigu | Clarifier avant d'exécuter |
| "Les candidats avec X, Y, Z" | Liste = souvent union | Mais syntaxe SQL = intersection |

#### Règles à suivre

1. **Alerter en cas d'ambiguïté** — Quand une requête implique plusieurs critères de filtrage ou des jointures, signaler le risque :
   > "Votre demande mentionne plusieurs critères. Pour être sûr de bien répondre : voulez-vous les éléments qui correspondent à **tous** ces critères (intersection), ou ceux qui correspondent à **au moins un** (union) ?"

2. **Expliciter les jointures** — Après chaque requête impliquant des jointures, expliquer en langage clair :
   > "J'ai utilisé une jointure qui **conserve uniquement** les candidats présents dans les deux tables (INNER JOIN). Les candidats présents dans une seule table sont exclus."

   Ou :
   > "J'ai utilisé une jointure qui **conserve tous** les candidats de la table principale, même s'ils n'ont pas de correspondance dans l'autre table (LEFT JOIN)."

3. **Privilégier LEFT JOIN par défaut** — Sauf indication contraire explicite, préférer LEFT JOIN pour éviter de perdre des données silencieusement. Un INNER JOIN qui exclut des lignes doit être un choix conscient, pas un effet de bord.

#### Formulation type pour les résultats

Après une requête avec jointures, inclure systématiquement :
> "Note sur les données : Cette analyse utilise une jointure [INNER/LEFT] entre [table A] et [table B].
> - Lignes dans A : X
> - Lignes dans B : Y
> - Lignes après jointure : Z
> [Si Z < X ou Z < Y] → Certaines lignes ont été exclues car elles n'avaient pas de correspondance."

## Mise à jour

Les fichiers sont versionnés dans git. Pour proposer une modification :
1. Créer une branche
2. Modifier le fichier
3. Ouvrir une pull request

Ou utiliser le lien "Faire une pull-request" depuis l'interface Connaissances.
