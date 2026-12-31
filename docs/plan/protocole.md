# Protocole d'exécution

`<plan>` = `docs/plan`. `<outils>` = `tools/plan`.

**Adaptations à ce chantier, prioritaires sur la suite du texte :**

- La branche de base est `poc/tdb`, jamais `main`. Rien n'est poussé sur `main`, aucun tag n'est créé.
- L'orchestratrice travaille dans un worktree sur `poc/tdb`.
- Chaque poussée sur `poc/tdb` annule la CI en cours et redéploie l'app de test (environ 11 minutes). Regrouper les fusions, attendre la fin du déploiement avant de pousser à nouveau. T11, T18 et T19 se suivent dans le DAG, car ils utilisent la même app. Pendant les mesures de T11, aucune poussée, même d'une autre tâche : les fusions attendent.
- **Demandes** : une fille qui écrit `DEMANDE ORCHESTRATRICE : <geste>` en dernière ligne attend 60 minutes au plus. Les chercher à chaque réveil, ramené à 5 minutes quand T11, T17, T18, T19 ou T20 tourne. Gestes admis : fusionner une PR de TDB de test vers `poc/tdb`, CI verte (D6) ; changer une variable de l'app de test ; la redémarrer. Toute autre demande est refusée et notée.
- **T02** : après fusion et déploiement, l'orchestratrice joue la preuve sur l'app de test. Verdict bon : elle pose `TDB_GITHUB_TOKEN` depuis `~/.config/autometa-poc/github-token`, sans l'afficher. Sinon, le jeton reste absent et les fiches suivent leur repli. T02 passe à `fusionnee` dès sa fusion, la preuve s'ajoute à son rapport.
- **Jeton absent pendant l'essai à 2 processus** de T11 : le retirer avant, le remettre après.
- **Tâche bloquée** : T11, T18, T19 et T20 partent dès que chaque dépendance est `fusionnee` ou `bloquee`. Les lancer à la main (`gen-prompt.py --note` avec la liste des absentes, puis `etat.py set`), car `etat.py pretes` ne les propose pas. Elles ne sont jamais bloquées en cascade.
- **Correctif** : un défaut trouvé par un constat ou une relecture de sécurité donne une fiche `taches/Txx-correctif-n.md` (les quatre sections), inscrite dans `dag.json` et lancée comme une tâche, 2 au plus par tâche d'origine. Après fusion et déploiement, la preuve échouée est rejouée.
- **CI de `poc/tdb`** : après chaque poussée de code, attendre la CI de ce sha (`gh run list --commit <sha>`) et son déploiement. Rouge : correctif, et aucune autre fusion avant. `make test` ne lance pas les tests d'intégration, la CI si, et le déploiement en dépend.
- **Push** : un `git push` simple part avec un compte GitHub sans droit ici et échoue en 403. Partout où ce protocole dit « pousser », utiliser la commande ci-dessous, sans changer la configuration git ni le compte actif de `gh` :
  ```bash
  git -c credential.helper= -c 'credential.https://github.com.helper=' \
    -c 'credential.https://github.com.helper=!gh auth git-credential' push origin HEAD
  ```
- **Commits d'état, de prompts et de constats** : message avec `[skip ci]`, poussés seuls, jamais avec du code. Ils ne relancent ainsi ni la CI ni le déploiement. Au premier, vérifier qu'aucun run ne part ; sinon, les garder en local jusqu'à la prochaine poussée de code.
- **Avant toute fusion et toute poussée** : `git fetch && git merge --no-edit origin/poc/tdb`, car les PR de TDB avancent la branche distante.
- **Rejeu** : la fille a supprimé ses conteneurs, le rejeu les recrée (« Base de test » du README). Porte « acceptation » : `uv run --frozen pytest tests -m "integration or e2e"`.
- **Verrou des suites lourdes** : `mkdir /tmp/tdb-suites.lock` pour le prendre, `rmdir` pour le rendre. Plus de 45 minutes : vérifier que son détenteur tourne encore.
- **Quota Claude épuisé** : attendre la réinitialisation, puis reprendre par un relais dans le même worktree.
- **`tdb.js`** : après la fusion d'une tâche qui change celui du gabarit ou ajoute un TDB, recopier celui du gabarit dans chaque `tdb/*` avant `make test`.
- **Migration** : une seule tête Alembic, sinon la fusion est refusée.
- App de test détruite après 72 h sans déploiement : pousser avant ce délai. Recréée, elle reprend les réglages de `~/.config/autometa-poc/app.env`.
- `main` avance : fusionner `origin/main` dans `poc/tdb` une fois par jour. Une seconde tête Alembic se corrige en rechaînant la migration de T01.

## Rôles

| Session | Où | Fait |
|---|---|---|
| Orchestratrice | worktree de `poc/tdb` | lit le DAG, génère les prompts, lance, surveille, rejoue, fusionne, pousse, tient l'état. **Ne code pas** |
| Fille | un worktree Orca par tâche, branche `tache/Txx-<slug>` | exécute sa fiche de bout en bout, commite, pousse sa branche, écrit son rapport |

Toute session applique la règle de relais (plus bas). L'orchestratrice qui démarre, relais compris, lit l'état et
`orca worktree list` avant toute action.

## Lancer l'orchestratrice

Depuis la session de préparation, une fois le plan commité :

```bash
~/.claude/skills/session-handoff/scripts/launch-handoff.sh --agent claude \
  --command "claude --dangerously-skip-permissions" --worktree <dépôt> \
  --prompt-file <dépôt>/<plan>/prompt-orchestratrice.md --title "Orchestratrice <chantier>"
```

`--worktree` attend un dossier connu d'Orca (`orca repo add`). Même procédure de dialogue de confiance que pour une fille.

## Boucle de l'orchestratrice

1. **Premier démarrage** : `caffeinate -dimsu` en arrière-plan, `python3 <outils>/check-dag.py <plan>` à OK,
   `python3 <outils>/etat.py <plan> init` si l'état manque, commit, push.
2. **Tâches prêtes** : `python3 <outils>/etat.py <plan> pretes` (dépendances `fusionnee`, plafond `max_paralleles`,
   une tâche `parallelisable: false` seule). Avant chaque lancement : `memory_pressure` à 25 % libre au moins.
3. **Lancer**, depuis `poc/tdb` à jour :
   ```bash
   python3 <outils>/gen-prompt.py <plan> Txx [--note "consigne propre"] > <plan>/prompts/Txx.md
   ~/.claude/skills/session-handoff/scripts/launch-handoff.sh --agent claude \
     --command "claude --dangerously-skip-permissions" --new-branch tache/Txx-<slug> --base poc/tdb \
     --prompt-file <plan>/prompts/Txx.md --title "Txx <titre>"
   python3 <outils>/etat.py <plan> set Txx en-cours --champ worktree=<chemin> --champ terminal=<handle>
   ```
   Commit de l'état et du prompt, push.
   - **Timeout ou « creation state unknown » : jamais de relance.** `orca terminal list` et `orca worktree list`
     d'abord. Une relance aveugle a créé jusqu'à 4 sessions concurrentes sur la même tâche.
   - **Dialogue de confiance** (premier Claude dans un dossier jamais ouvert) : le lanceur échoue avec `target agent did
     not reach an input prompt` mais affiche `created handle=...`. L'option par défaut est « No, exit » : jamais Entrée
     d'abord, `1` ne marche pas. Vérifier le chemin à l'écran, puis :
     ```bash
     orca terminal send --terminal <handle> --text $'\x1b[A'   # « Yes, I trust this folder »
     orca terminal send --terminal <handle> --text $'\r'
     orca terminal send --terminal <handle> --text "$(cat <plan>/prompts/Txx.md)" --enter
     ```
     Lire le terminal pour vérifier que le tour a démarré.
4. **Surveiller** toutes les 10 minutes : commande `sleep 600` en arrière-plan (la notification de fin réveille la
   session) ou `Monitor`. À chaque réveil, pour chaque fille : `git -C <worktree> log --oneline poc/tdb..`, présence du
   rapport, fin de l'écran (`orca terminal read --terminal <handle>`), âge des verrous partagés. Fille sans commit depuis
   30 minutes : lire l'écran, relancer par un relais dans le même worktree si elle est arrêtée. Chaque surprise :
   `etat.py <plan> piege "..."` tout de suite.
5. **Fusionner** quand une fille écrit `Txx : fini`. Trois portes, dans l'ordre :
   1. **Rejeu** : relancer la section « Vérification » de la fiche dans son worktree. Le rapport ne vaut pas preuve.
   2. **Acceptation** : si le chantier a un oracle (parité, parcours e2e, smoke), rejouer les cas attendus par la tâche
      et ceux des tâches déjà fusionnées. Un cas déjà vert qui devient rouge bloque.
   3. **CI** : `git merge --no-ff tache/Txx-<slug> -m "fusion Txx : <titre>"`, puis `chantier.verification` sur `poc/tdb`.
   Vert : push, retrait du worktree, `etat.py set Txx fusionnee`, ajout des `faits` établis par le rapport. Rouge :
   annuler la fusion locale non poussée, renvoyer l'erreur à la fille dans son terminal, avec la **fin** de la sortie.
   Après 2 échecs : `bloquee` avec la raison, et continuer le reste. Les branches ne sont jamais supprimées.
   Fichiers d'assemblage (registre de modules, routeur, lockfile, index d'exports) : conflits attendus, résolus à la
   fusion en gardant les deux côtés.
6. Recommencer en 2. Une dépendance bloquée : lancer la suite si sa fiche le permet, avec l'hypothèse notée, sinon
   `bloquee` en cascade.
7. **Fin** quand tout est `fusionnee` ou `bloquee` : `<plan>/rapport-final.md` (format dans `~/.claude/skills/orchestrer-chantier/references/format.md`), commit, push,
   notification (`PushNotification` si disponible). L'orchestratrice s'arrête.

## Session fille

1. Corriger la branche si Orca l'a préfixée (`git branch -m tache/Txx-<slug>`).
2. Lire, dans l'ordre : `chantier.a_lire`, le protocole, sa fiche, les rapports de ses dépendances.
3. Exécuter la fiche, commiter au fil de l'eau, pousser sa branche.
4. Lancer « Vérification » puis `chantier.verification`. Ne rien déclarer vert sans la sortie de commande.
5. Écrire `<plan>/rapports/Txx.md`, dernier commit « Txx : fini », push, s'arrêter.
6. Une question sans réponse : trancher au plus simple dans le respect des décisions, le noter, continuer. Ne jamais
   attendre un humain. Ne jamais fusionner dans `poc/tdb` ni toucher à l'état.

## Relais

- Skill `session-relay` actif si possible (relais automatique par hooks). Sinon, règle écrite dans chaque prompt : à
  50 % de contexte, ou après chaque grande étape sans indicateur fiable, skill `session-handoff` dans le même worktree
  (`--worktree`), avec `--command "claude --dangerously-skip-permissions"`.
- Contenu du relais : tâche et fiche, branche, worktree, commits faits, ce qui reste, commandes de vérification,
  décisions prises seul, pièges, et la règle elle-même.
- L'orchestratrice relaie au plus tard après une fusion si elle dépasse 40 % : elle passe l'état, les terminaux des
  filles en cours et son prompt.

## Ressources partagées

- Suites lourdes (intégration, e2e, charge) : une à la fois sur la machine, par un verrou (`with-lock.sh` ou équivalent),
  dont l'orchestratrice surveille l'âge.
- Ports : chaque serveur de test prend un port libre et s'arrête à la fin. Ne jamais tuer un processus qu'on n'a pas lancé.
- Charge : workers de test limités (Vitest `maxForks=2`, Playwright `--workers=1`). Pas de watch laissé ouvert.
- Déploiements : un plafond par tâche, écrit dans `chantier.regles`.
