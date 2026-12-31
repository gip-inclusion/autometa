# T20 · Recette finale

## But
Donner à Clément un verdict fiable : test final joué, bénéfices constatés, annoncé comparé au livré.

## Contexte
- Session neuve. Un rapport ne vaut pas preuve.
- Test final : première section de `docs/plan/decisions.md`. Bénéfices B1 à B6 : `docs/plans/tdb-poc.md`, section 7.
- À lire : les 19 fiches et leurs rapports dans `docs/plan/rapports/`, les constats de `docs/plan/constats/` (S1 par T11, S2 par T18, S3 par T19), `docs/plan/etat.json`.
- Fin du POC : `HORS/recherche/prerequis-et-risques.md`, sections 5 et 10.
- App : `gh pr list --head poc/tdb --base main --json number,url` donne le numéro N, l'app s'appelle `autometa-staging-prN`. Session : `~/.config/autometa-poc/session.json`, jamais affichée.

## Périmètre
Tout s'écrit dans `docs/plan/constats/recette.md`. Aucune correction de code : un défaut est décrit avec sa tâche d'origine.

**1. Test final, sur l'app de test**
- Noter le sha servi. Depuis le chat, créer un TDB au slug `recette-poc` : une requête agrégée sur une table `public` du TDB simple, avec un filtre région et l'export sur ce filtre.
- Le suivre dans ses trois états, heure et lien notés : brouillon dans le panneau, interne après fusion de sa PR, publié par le bouton de sa fiche.
- Modifier ensuite le brouillon et revenir en arrière. Vérifier que l'interne et le publié n'ont pas changé.
- Donnée changée : rouvrir le simple, comparer `read_at` à celui noté par T11. Moins d'une nuit écoulée : `non prouvé`, commande donnée à Clément.
- Vérifier que chaque preuve de la section 6 a une ligne dans un constat. Absente, elle compte comme `non prouvé`.

**2. Bénéfices**, une ligne chacun : `réussi`, `échoué` ou `non prouvé`, avec mesure et commande.

| Code | Contrôle |
|---|---|
| B1 | Aucun `cron.py` dans `tdb/`, aucune tâche planifiée pour ces TDB |
| B2 | Délai mesuré par T11 en base locale, et constat après la nuit sur l'entrepôt s'il existe |
| B3 | Rejouer une ouverture en cache et une à froid du simple et du lourd, comparer aux seuils D13 |
| B4 | Lire les réponses reçues par le navigateur sur le simple et le lourd : seules les colonnes affichées sont présentes. Noter les noms, jamais les valeurs |
| B5 | Rejouer le test du registre à signature fausse et l'envoi de SQL à l'API |
| B6 | Résultat du retour arrière ci-dessus et de la preuve P2 de T19 |

**3. Annoncé contre livré**
- Pour chaque tâche T01 à T19 : chaque condition de « Fini quand » reçoit `livré`, `partiel` ou `absent`, avec le fichier ou la commande qui le montre.
- Rejouer au moins une preuve négative dans chacune de T01, T02, T03, T04, T07, T13, T15 et T16, dans un worktree jetable. Aucune garde retirée n'est commitée.
- Chaque décision de `decisions.md` : une ligne, `respectée` ou `écart`.
- Contrôler l'absence de secret et de donnée personnelle dans `origin/main..origin/poc/tdb`, et de tout commit du chantier dans `main`.

**4. À faire par Clément**, numéroté et classé par urgence, avec la commande ou l'écran :
- révoquer le jeton GitHub de l'app et le retirer de l'app de test ;
- faire relire les zones critiques touchées, listées par fichier ;
- faire valider les seuils (Yannick, Diego), la licence de `pglast`, la suite de l'isolation (CH3, Louis-Jean) ;
- décider du sort des TDB `essai-s2`, `essai-s3` et `recette-poc`, des preuves notées `non prouvé`, et des sujets de la section 11 du POC ;
- nettoyer : préfixes `tdb/` et `dashboards/poc-tdb/` des buckets de staging, environnement GitHub `tdb-poc`, `~/.config/autometa-poc`, partage des 2 bases Notion avec l'intégration de staging, PR vers `main` (sa fermeture détruit l'app) ;
- garder hors de `main` le commit qui ouvre `.github/**` aux sessions, traiter le point A2 des prérequis.

- Demande à l'orchestratrice (fusion de la PR de `recette-poc`) : écrire `DEMANDE ORCHESTRATRICE : fusionner la PR #n` comme dernière ligne à l'écran, puis interroger `gh pr view n --json state` chaque minute, 60 minutes au plus. Sans fusion à ce terme, les états suivants sont « non prouvé ».
- Repli : app indisponible plus de 60 minutes, jouer le test final en local avec `AGENT_BACKEND=fake` et noter « non prouvé sur l'app ». Jeton GitHub absent : même repli pour le brouillon et la fusion, avec `tests/fake_github.py`. Tâche bloquée : `absent`, avec sa raison.
- Décisions : D1, D4, D5, D13, D16. Hors périmètre : exécuter le nettoyage ou la révocation (Clément), `docs/plan/rapport-final.md` (orchestratrice), correction des défauts (nouvelle tâche).

## Vérification
```bash
git fetch origin
make lint && make test
git log --oneline origin/main..origin/poc/tdb | wc -l
find tdb -name cron.py
gitleaks detect --log-opts=origin/main..origin/poc/tdb
/usr/bin/grep -cE '^\| B[1-6] \|' docs/plan/constats/recette.md
/usr/bin/grep -oE '^\| T(0[1-9]|1[0-9]) \|' docs/plan/constats/recette.md | sort -u | wc -l
```
- `find` ne rend rien, les deux dernières commandes rendent 6 et 19. `gitleaks` absent de la machine : prendre le résultat du job Security de la PR et le citer.
- Preuve négative : chaque garde retirée donne un test rouge, fin de sortie citée.

## Fini quand
- La première ligne de `recette.md` est le verdict du test final : réussi, partiel ou échoué, avec la raison.
- Les 6 bénéfices, les 19 tâches et toutes les décisions ont chacun leur ligne.
- Chaque point du périmètre 4 figure dans la liste, ou y est « sans objet » avec sa raison.
- Aucun secret, email ni donnée personnelle dans le fichier.
