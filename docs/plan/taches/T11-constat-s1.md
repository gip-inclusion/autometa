# T11 · Constat S1

## But
Donner un résultat mesuré à chaque preuve S1 de `docs/plans/tdb-poc.md` (section 6), réussi ou non. Clément et la data savent alors ce que vaut la lecture en direct.

## Contexte
- L'app de test sert le code fusionné dans `poc/tdb` : T02, T06, T09 et T10 y sont.
- App : `gh pr list --head poc/tdb --base main --json number,url` donne le numéro N, l'app s'appelle `autometa-staging-prN`.
- Commandes, session enregistrée, limites Scalingo : `HORS/recherche/prerequis-et-risques.md`, sections 5 à 7. Session : `~/.config/autometa-poc/session.json`, jamais affichée.
- Scripts de comparaison : rapports de T09 et T10. Clés de cache : rapport de T06. Commande L1 : rapport de T03.
- Même entrepôt que la prod : une mesure à la fois. La data reconstruit ses tables entre 1 h et 10 h : une mesure faite dans cette plage porte son heure, et une comparaison de chiffres est rejouée si une table a changé pendant le passage.

## Périmètre
- `docs/plan/constats/s1.md` : une ligne par preuve (attendu, mesuré, verdict `réussi`, `échoué` ou `non prouvé`, commande, sha, date). Puis les limites et B1 à B5.
- `docs/plan/constats/mesures_s1.py` : reçoit l'adresse de l'app et le chemin de la session, ouvre un TDB avec Playwright et la session, mesure jusqu'au dernier contenu affiché, et lance N ouvertures simultanées. Aucun cookie ni contenu dans la sortie.

| Preuve | Mesure |
|---|---|
| Mêmes chiffres | Les deux scripts de comparaison, le même jour, dans un conteneur ponctuel (`scalingo run --file`). Lourd : avec la table des communes de l'entrepôt, puis avec `zones-emploi.json` |
| Vitesse à froid | 3 ouvertures par TDB, toutes les clés `tdb:*` effacées avant chacune, par un conteneur ponctuel (la clé est une empreinte, on ne peut pas viser un seul TDB). Seuils : 5 s et 20 s |
| Cache | Deuxième ouverture sous 1 s, aucune ligne « non en cache » dans `tdb_runs` |
| Donnée changée | Test d'intégration de T06 : reconstruire puis modifier une table, réponse neuve en 60 s. Entrepôt : noter `read_at` et l'heure, relus par T20 après une nuit |
| L1 | Jeu de requêtes de T03 : 100 % des interdites refusées, toutes celles de `tdb/*` acceptées |
| Filtres seuls | Sur l'app : corps avec `sql`, filtre inconnu, mauvais type, tous en 400 |
| Lecture seule, temps borné | Conteneur ponctuel, connexion du moteur, sans passer par L1 : un `UPDATE … WHERE false` refusé, `pg_sleep(40)` coupé à 25 s |
| Plusieurs processus | `WEB_CONCURRENCY=2`, 10 ouvertures à froid : une exécution par requête dans `tdb_runs`, et une page de conversation répond en moins de 1 s pendant les ouvertures |
| Agent | Voir ci-dessous |

- **Essai de l'agent**, sans les skills de T14, qui n'existent pas encore : dans le chat, demander un petit TDB sur `public.organisations`, en donnant dans le message le chemin du gabarit et la commande L1. L'agent écrit manifeste et SQL dans son dossier de travail, lance L1, puis recopie les fichiers dans sa réponse. T11 les repasse dans L1 sans les corriger. Un seul message d'aide permis, noté. L'essai avec les skills est refait par T18.
- Écart de chiffres dû au SQL : le corriger dans `tdb/<slug>/sql/`, rejouer avec `--sql-dir` sur les fichiers envoyés au conteneur. Deux corrections au plus par TDB, puis `échoué` : ce TDB garderait l'ancien mode. La vitesse mesurée reste celle du sha déployé, à rejouer par T20.
- Lourd au-dessus de 20 s : verdict `échoué`, et la demande à la data de T10 est complétée avec la mesure.
- `WEB_CONCURRENCY` est changé par l'orchestratrice (D5) : écrire `DEMANDE ORCHESTRATRICE : WEB_CONCURRENCY=2` en dernière ligne à l'écran, lire la variable chaque minute, 60 minutes au plus, sinon `non prouvé`. Même demande pour revenir à 1, même si la mesure échoue. Noter le sha déployé avant et après chaque mesure ; s'il change, recommencer, 2 reprises au plus, puis `non prouvé`.
- App ou session indisponible après 3 essais espacés de 10 minutes : preuve locale avec `demo`, verdict `non prouvé`, commande à relancer.
- Décisions : D12, D13. Hors périmètre : brouillon et mise en ligne (T18), diffusion (T19), correction du moteur (défaut noté pour l'orchestratrice).

## Vérification
```bash
make lint && make test
uv run --frozen pytest -m integration tests/ -k tdb
uv run --frozen ruff check docs/plan/constats
uv run --frozen python docs/plan/constats/mesures_s1.py --help
scalingo --app <app de test> env | /usr/bin/grep '^WEB_CONCURRENCY='
/usr/bin/grep -cE '\| (réussi|échoué|non prouvé)' docs/plan/constats/s1.md
```
- Le dernier `grep` rend 9 ou plus.
- Preuve négative 1 : sans le fichier de session, l'API du TDB répond 401.
- Preuve négative 2, en local seulement : retirer la lecture seule du moteur, le test d'écriture devient rouge ; la remettre. Même chose pour le délai et pour l'exécution unique.
- Relire `constats/s1.md` : ni nom, ni identifiant de contrat, ni URL signée, ni secret.

## Fini quand
- Les 9 preuves S1 du POC, essai de l'agent compris, ont un verdict et une mesure, ou `non prouvé` avec sa raison.
- Les 3 durées de chaque ouverture à froid sont écrites, pas seulement leur médiane.
- `WEB_CONCURRENCY` vaut 1 sur l'app de test.
- À faire par Clément : envoyer la demande à la data, si le lourd dépasse 20 s.
