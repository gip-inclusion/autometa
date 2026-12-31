# Décisions du chantier POC TDB

But : construire le POC de la refonte des TDB (S1 à S3) sur `poc/tdb`, sans intervention de Clément après le lancement.
Test final : sur l'app de test, un TDB créé depuis le chat passe de brouillon à interne puis à publié, et chaque preuve de la section 6 de `docs/plans/tdb-poc.md` a un résultat mesuré, réussi ou non.

Les codes E, H, N viennent de `docs/plans/tdb-poc.md`, les codes CH de l'inventaire (`existant.md`, gardé hors git, chemin dans le README).
Toutes les décisions sont validées par Clément.

## Validées par Clément

| Code | Sujet | Décision | Source |
|---|---|---|---|
| D1 | Périmètre | S1, S2 et S3 d'une traite, sans arrêt. Une tâche préalable regroupe tout ce que Clément doit créer ou lancer | 30/12 |
| D2 | Front | Gabarit actuel partout, pas de React ni de compilation | 30/12 |
| D3 | Branches | Tout vit sur `poc/tdb`, rien dans `main`. TDB dans `tdb/<slug>/` | E5, E6 |
| D4 | Droits Git | Les filles poussent `tache/*`, l'orchestratrice fusionne et pousse dans `poc/tdb`. Jamais de push sur `main`, de `--force` ni de `--no-verify` | 30/12 |
| D5 | App de test | L'orchestratrice ouvre la PR vers `main`, jamais fusionnée, pose le label `review-app` et les variables de cette app | 30/12 |
| D6 | PR de TDB de test | L'orchestratrice les fusionne dans `poc/tdb`, CI verte. Clément reprend la relecture après le chantier | 30/12, remplace H3 pendant le chantier |
| D7 | Jeton GitHub de l'app | Jeton classique au nom de Clément, posé après la limitation de l'environnement de l'agent (E3) | 30/12, remplace E7 |
| D8 | Noms des TDB | Vrais noms permis dans `tdb/`. Aucune donnée personnelle ni secret dans le dépôt | 30/12, remplace la règle « jamais de nom » |
| D9 | Brouillon | Mêmes droits que la conversation : qui la lit voit, qui y écrit modifie | CH14, remplace D4 du design sur ce point |
| D10 | Isolation | Contrôle du code en CI, CSP et relecture. Limite connue, écrite dans le constat de S2 | CH3 |
| D11 | Copie dans S3 | La CI prévient l'app, qui vérifie la version sur GitHub et copie les fichiers | CH12 |
| D12 | Mesures | 3 mesures par temps d'ouverture, 10 ouvertures simultanées sur 2 processus | N1, N2 |
| D13 | Seuils | Mêmes chiffres, cache sous 1 s, 5 s (simple), 20 s (lourd), donnée visible en 60 s | E4 |
| D14 | Cas de test | Simple entier, lourd limité à une zone et jamais publié, Notion limité à la carte | E2 |
| D15 | Intégré et API externe | Page de test pour l'intégré, Notion seule | H1, H2 |
| D16 | Jeton et mise en prod | Aucun réglage sur la prod. Le jeton ne doit pas fuir : posé après la preuve de T02, lu par l'app seule, jamais journalisé, révoqué à la fin | 30/12 |
| D17 | Contrôle du SQL (`pglast`) | Dans la CI et dans l'app | 30/12, remplace E8 |
| D18 | Fichiers des TDB de test | Lus dans le stockage de prod, copiés hors git | 30/12, fait |
| D19 | Publié | Un export par région dans le bucket public, plus la France entière (N3) | 30/12 |
| D21 | Petits effectifs dans le publié | Pas de masquage dans le POC : mêmes chiffres que l'interne. À faire avant toute vraie publication | 30/12 |
| D22 | TDB d'essai `essai-s3` | Organisations par région, pour prouver l'intégré et la publication sur de vraies données | 30/12, complète D14 |
| D23 | Qui publie | Un bouton de la fiche du TDB, pas l'agent | 30/12 |
| D25 | Carte Notion | 7 couleurs, 2 bases. Les deux catégories tirées des comptes rendus et des actions ne sont pas reprises | 30/12 |
| D26 | SQL refusé dans un brouillon | L'agent voit l'erreur et met la requête en conformité, dans la même réponse ou au début de la suivante. La requête refusée ne s'exécute jamais. Le travail du tour est enregistré quand même | 30/12 |
| D27 | Écrans du lourd | Compteurs et liste de contrats pour une zone. Retirés : carte, contacts, noms, PASS, bilans, totaux nationaux, export CSV | 30/12 |
| D24 | Fraîcheur des données Notion | 1 minute de cache, puis dernière bonne réponse gardée 24 h pour les pannes. Environ 100 fiches : la lecture est courte | 30/12 |
| D20 | Choix techniques CH1, CH2, CH5 à CH7, CH9 à CH11, CH13, CH15 à CH25 | Recommandations de l'inventaire, et les valeurs ci-dessous | 30/12 |

Valeurs techniques de D20, posées par les fiches : attente d'une place 10 s, lecture 25 s, total 28 s (T04) ; versions gardées 50 s, plafond Redis 128 Mo, verrou 40 s (T06) ; branche `tdb/<slug>-<8 hex>` (T08) ; 2 corrections de SQL par TDB (T11) ; 5 Mo par fichier, 30 s par enregistrement (T12) ; 5 essais sur 10 min (T13) ; attente de 60 s (T14) ; publication jugée en échec après 10 min (T15) ; jeton d'intégré de 60 min (T16) ; liste des fonctions SQL admises et refus d'un filtre inutilisé (T03).
