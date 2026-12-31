# POC de la refonte des TDB

Statut : à relire par Clément. Écrit le 30/12/2026. Rien n'est construit.

Schéma : `tdb-poc-schema.svg`, dans ce dossier. Les codes D, M, V, T, Q, F renvoient aux documents de conception (`tdb-design.md` et `tdb-decisions.md`, dépôt principal, non suivis par git). Les TDB de test sont désignés ici par leur rôle.

## 1. But

Vérifier sur de vrais TDB que :

1. le moteur commun fonctionne : le TDB lit l'entrepôt à l'affichage, avec les bons chiffres, assez vite ;
2. les quatre utilisations fonctionnent : brouillon, interne, intégré, publié ;
3. le cycle de vie fonctionne, du brouillon créé par l'agent jusqu'à la publication ;
4. les bénéfices attendus se constatent (section 7).

Le réseau, le CDN et la connexion existants sont réutilisés.

## 2. Périmètre

| | Contenu | Raison |
|---|---|---|
| **Construit** | Moteur, API, contrôle du SQL (L1), cache, registre, lecteur, versions, CI des TDB, export du publié | Cœur du design |
| **Simplifié** | Intégré dans une page de test, une seule API externe, relecture humaine | Suffit à prouver le mécanisme sans dépendre d'une autre équipe |
| **Réutilisé** | Connexion par l'app, panneau TDB du chat, buckets, CDN, entrepôt | Existe déjà |
| **Hors POC** | L2 et merge automatique | Q6 ouvert |
| | Écritures, historiques, copies de sources externes (D18, M5, M6, D4f) | Décision TDB par TDB |
| | Calcul Python (Q22) | Sans réponse à ce jour |
| | Suppression d'un TDB (F4) | Parcours non défini |
| | React et sa compilation (D1, D13, build Vite de D2) | Clément, 30/12 : le POC garde le gabarit actuel |
| | Migration des TDB existants (V13), second Redis (V9) | Après la preuve |

## 3. Organisation

- Tout le POC vit sur une branche longue, `poc/tdb`, qui joue le rôle de `main`. Rien n'entre dans `main` avant la fin du POC.
- Les TDB vivent dans `tdb/<slug>/` : front, manifeste, SQL. Une CI dédiée se lance quand ce dossier change.
- L'agent ouvre ses PR vers `poc/tdb`. L'orchestratrice fusionne les PR de TDB de test pendant le chantier, Clément reprend la relecture ensuite. Aucune règle GitHub ne protège cette branche.
- Une PR `poc/tdb` vers `main`, jamais fusionnée pendant le POC, porte le label `review-app`. Elle fournit une app Scalingo de test avec ses propres PostgreSQL et Redis.
- À la fin, le code retenu entre dans `main` par des PR normales, relues.

## 4. Cas de test

| Rôle | Profil | Repris dans le POC | Étapes |
|---|---|---|---|
| **Simple** | 8 requêtes sur `public`, sans API. Filtre par région | Tout | S1, S2, S3 |
| **Lourd** | Extraction nationale puis classement en Python. Données personnelles | Compteurs par mois et liste des contrats, pour une zone | S0, S1 |
| **Notion** | Carte par département : Notion et `raw*` | 2 bases Notion et une requête sur l'entrepôt | S3 |

Le lourd reste interne. Il n'est ni publié, ni intégré, ni copié dans un fichier du dépôt.

## 5. Étapes

Les étapes s'enchaînent sans arrêt (Clément, 30/12). Tout ce que Clément doit créer ou lancer lui-même est regroupé dans une tâche préalable, pour que la suite soit autonome. Chaque étape se termine par un constat écrit.

### S0 : vérifier sans code

| Test | Réussi si | Sinon |
|---|---|---|
| A1 : le compte lit les versions des tables dans `pg_catalog` et `pg_stat_user_tables` | Version lisible pour chaque table des cas de test | Demander le droit à la data, ou revoir la clé du cache (D5) |
| Limite de connexions de l'entrepôt | Compatible avec un pool dédié | Réduire le pool, une exécution à la fois par requête |
| Requête principale du lourd, réécrite en SQL pour une zone | Moins de 20 s, mêmes chiffres que le TDB actuel | Demander à la data un modèle `reporting` pré-agrégé avant S1 |

Claude lance les requêtes (Clément, 30/12).

### S1 : lecture

1. Manifeste et L1, avec le SQL du TDB simple écrit par l'agent.
2. Moteur et API, puis cache avec versions des tables.
3. TDB simple avec le gabarit actuel, adapté pour envoyer ses filtres au serveur.
4. TDB lourd.

### S2 : fabrication

1. Limiter l'environnement de l'agent à une liste fermée de variables (E3), avant tout nouveau secret.
2. Brouillon : branche, un commit par tour, aperçu dans le panneau, retour arrière.
3. PR, CI, fusion, mise en ligne automatique, registre et nettoyage.

### S3 : diffusion

1. Publication du TDB simple dans le bucket public de test.
2. TDB intégré dans une page de test, avec un jeton signé.
3. TDB Notion.

## 6. Preuves par bloc

Seuils validés par Clément (E4) : mêmes chiffres, cache sous 1 s, première ouverture sous 5 s (simple) et 20 s (lourd), donnée visible en 60 s. Validés aussi : 3 mesures par temps d'ouverture (N1), 10 ouvertures simultanées sur 2 processus (N2). À faire valider par Yannick et Diego.

Le reste est proposé par Claude et attend l'accord de Clément, dont :

- N3 : publié exporté pour chaque région.

### S1

| Bloc | Hypothèse | Expérience | Réussi si | En cas d'échec |
|---|---|---|---|---|
| M1, D16 | La lecture en direct donne les mêmes chiffres | Comparer avec le TDB actuel, le même jour | Aucun écart inexpliqué | Corriger le SQL, sinon garder l'ancien mode pour ce TDB |
| M1, D16 | Elle est assez rapide | Première ouverture, cache vide, 3 mesures | Sous 5 s (simple), sous 20 s (lourd) | Modèle `reporting` pré-agrégé par la data |
| M2, D5 | Le cache évite de relire l'entrepôt | Deuxième ouverture | Sous 1 s, aucune requête métier sur l'entrepôt | Revoir la clé ou la taille des réponses |
| M2, D5 | Une donnée changée est visible vite | Base locale : reconstruire puis modifier une table. Entrepôt : constater après la nuit | Nouvelle réponse en 60 s au plus | Revoir la version des tables (V8) |
| M3, D12 | L1 refuse tout SQL dangereux | Jeu de requêtes interdites, dont `query_to_xml` et une écriture dans un `WITH` | 100 % refusées, aucune requête légitime refusée | Resserrer ou compléter la liste de fonctions |
| D6 | Le navigateur n'envoie que des filtres | Envoyer du SQL, un filtre inconnu, un mauvais type | Tout est refusé | Bloquant |
| D8, D17 | Le compte ne peut que lire, dans un temps borné | Tenter une écriture, puis une requête trop longue | Écriture refusée, requête coupée | Bloquant |
| D15, V10 | Plusieurs processus se partagent le travail | 2 processus, 10 ouvertures simultanées à froid | Une seule exécution par requête, le chat répond | Verrou dans Redis, pool séparé |
| Agent | L'agent écrit un manifeste valide | Le lui demander depuis le chat | Accepté par L1 sans correction d'un développeur | Améliorer ses consignes et les messages de L1 |

### S2

| Bloc | Hypothèse | Expérience | Réussi si | En cas d'échec |
|---|---|---|---|---|
| D4 | L'auteur travaille sans risque | Modifier un brouillon, revenir en arrière | L'interne ne change pas, la version précédente revient | Revoir le commit par tour |
| D4c | Une seule PR par TDB | Deuxième conversation sur le même TDB | Bloquée, avec le lien de la PR en cours | Verrou en base |
| D2, D4d, D10 | Une fusion met en ligne sans geste | Fusionner une PR de TDB | Nouvelle version servie | Relance manuelle de la CI |
| D4b, D4e | Rien d'ancien ne reste servi | Fusionner deux fois | Une seule version interne, registre à jour | Corriger le nettoyage |
| D2b, V15 | Un TDB ne peut appeler que son API | Appel extérieur, appel à un autre TDB | Refusés, le panneau du chat marche encore | Voir avec Louis-Jean, qui a écrit le panneau |
| D7b, D11 | Adresse et jeton prévus suffisent | Parcours complet | PR ouvertes par l'app, jeton invisible pour l'agent | Revoir les droits du jeton |

D3 (une seule app) est une contrainte de construction. D14 (L2) est remplacé par la relecture de Clément.

### S3

| Bloc | Hypothèse | Expérience | Réussi si | En cas d'échec |
|---|---|---|---|---|
| D9, T5, D7a | Un export suffit au publié | Exporter les réponses pour chaque région | Tous les filtres marchent, aucun appel au serveur | Étudier O26 |
| P2 | L'interne évolue sans casser le publié | Retirer une colonne de l'interne | Le publié ne change qu'à la republication | Fusion = republication (O24) |
| D4b | Dépublier et republier fonctionnent | Enchaîner les deux | Ancienne version retirée, CDN vidé | Corriger le nettoyage |
| T6, V3, D7c | Un intégré ne voit que son périmètre | Deux jetons, un jeton expiré, un jeton sans périmètre | Données disjointes, les deux derniers refusés | Bloquant |
| M4 | L'appel direct à Notion convient | Ouverture à froid, en cache, API coupée | Latence mesurée, dernière bonne réponse servie en cas de panne | Copie par la data (O32) ou par autometa (O35) |

## 7. Bénéfices à constater

| Code | Bénéfice | Constat attendu |
|---|---|---|
| B1 | Plus de cron par TDB | Les TDB de test tournent sans `cron.py` |
| B2 | Données plus fraîches | Donnée visible en 60 s au plus après un changement de table |
| B3 | Rapide malgré le direct | Seuils de S1 tenus |
| B4 | Pas de données brutes exposées | Le navigateur ne reçoit que les réponses affichées |
| B5 | SQL maîtrisé | Seules les requêtes relues s'exécutent |
| B6 | Modifier sans casser | Retour arrière sur le brouillon, publié stable |

## 8. Prérequis

| Sujet | État au 30/12 |
|---|---|
| Entrepôt accessible depuis staging | Même base et même compte que la prod, vérifié |
| Connexion par l'app | Codée, active sur staging. À activer sur l'app de test |
| Fusion sans approbation hors `main` | Vérifié |
| `pglast` | Compatible Python 3.14, vérifié. Licence GPL : dans la CI et dans l'app du POC, à faire confirmer avant `main` |
| Versions des tables lisibles, limite de connexions | Vérifié en S0 : lisibles, aucune limite propre au compte |
| Écriture dans le bucket public de test | **À vérifier avant S3** |
| Jeton GitHub classique, `public_repo` seul | **À créer par Clément avant S2** |
| Yannick prévenu | **À faire avant S1** : le design lui attribuait le POC |

## 9. Décisions validées par Clément

| Code | Décision |
|---|---|
| E0 | Tout le parcours, construit en étapes |
| E1 | Gabarit actuel sur tout le POC, pas de React |
| E2 | Trois cas de test (section 4) |
| E3 | Environnement de l'agent limité avant S2 |
| E4 | Seuils listés en tête de la section 6, plus N1 et N2 |
| E5 | Dossier `tdb/` dans le dépôt actuel |
| E6 | App de test du POC, rien dans `main` |
| E7 | Jeton GitHub classique au nom de Clément |
| E8 | `pglast`, dans la CI et dans l'app |
| E9 | Clément construit avec Claude, Yannick donne son avis sur le SQL et l'entrepôt |
| H1 à H3 | Page de test pour l'intégré, Notion seule, relecture par Clément après le chantier |

## 10. Risques

| Code | Risque | Réponse |
|---|---|---|
| R1 | Sans déploiement pendant 72 h, l'app de test et sa base sont détruites | Un push la recrée. App permanente si cela gêne |
| R2 | En cas de conflit avec `main`, la CI ne se lance plus | Intégrer `main` régulièrement |
| R3 | Buckets partagés avec staging | Préfixe réservé au POC |
| R4 | Chaque fusion de TDB relance la CI et le déploiement de l'app | À éviter quand seul `tdb/` change |
| R5 | Le lancement manuel de la CI exige son fichier dans `main` | Lancement automatique pendant le POC |
| R6 | La zone du lourd est calculée en Python | Testé en premier, en S0 |
| R7 | Le lourd contient des données personnelles | Interne seulement, aucune donnée dans le dépôt |

## 11. Reste ouvert après le POC

Q6 (L2), Q22 (calcul Python), F4 (suppression), D18 (écritures), M5 et M6, V13 (migration), et l'accès par zone des TDB à lien secret (V16).
