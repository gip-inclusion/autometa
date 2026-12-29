# Mémoire utilisateur

## Ce que je veux

Que chaque personne puisse dire une fois à Autometa qui elle est, ce qu'elle fait et comment elle
aime travailler, et qu'Autometa en tienne compte dans toutes ses conversations du site. Que l'agent
aide à garder cette mémoire à jour en proposant des changements, sans jamais rien enregistrer sans
mon clic, et que la mémoire ne grossisse pas sans fin.

## Ce qui devra marcher

DOD-1 — [du brief : « Proposer aux utilisateurs de créer une mémoire »] Dans une conversation du
  site, j'écris `/my_memory` suivi de ma demande en langage libre (montrer, ajouter, modifier,
  supprimer, donner une échéance) et l'agent le fait. Ce que j'ai enregistré est toujours là dans
  mes autres conversations ; une suppression est définitive.

DOD-2 — [du brief : « un contexte propre à chaque personne »] Je ne lis et ne modifie que ma propre
  mémoire, admin compris : désigner le souvenir d'une autre personne répond « introuvable », et rien
  chez elle ne change.

DOD-3 — [du brief : « injecté dans chaque conversation »] Dans une conversation du site, l'agent
  reçoit à chaque message la mémoire de la personne qui l'a écrit, avec sa taille et le plafond ; un
  changement vaut dès le message suivant, dans toutes mes conversations. Dans une conversation à
  plusieurs, chaque message ne reçoit que la mémoire de son auteur.

DOD-4 — [décision du 23/12 : « Slack : aucune mémoire »] Dans une conversation née sur Slack, même
  reprise sur le site, l'agent ne reçoit aucune mémoire, ne propose rien, et `/my_memory` répond que
  la mémoire ne vaut que sur le site.

DOD-5 — [décisions des 22 et 29/12 : « l'agent propose, on garde la carte »] Quand l'agent repère un
  fait durable sur moi, ou quand j'écris « retiens… » ou « oublie… » sans `/my_memory`, une carte
  apparaît dans la conversation (ajouter, remplacer ou retirer tel souvenir) avec Garder et Ignorer.
  Rien n'est enregistré avant que je clique sur Garder. Une réponse porte au plus une carte : une
  seconde proposition dans le même tour est refusée.

DOD-6 — [décision du 23/12 : « validation par un bouton »] Seule la personne pour qui la carte a été
  faite voit les boutons ; un clic venant de quelqu'un d'autre est refusé et ne change aucune
  mémoire. Une carte ne s'applique qu'une fois, même cliquée deux fois, et affiche ensuite son état.

DOD-7 — [décision du 29/12 : « skill en langage libre »] Le skill n'écrit directement que si le
  message auquel l'agent répond commence par `/my_memory` ; sinon l'écriture est refusée et seule une
  carte est possible.

DOD-8 — [décision du 22/12 : « plafond, jauge, alerte à 90 % »] Montrer ma mémoire affiche
  « N / 4 000 caractères », avec un avertissement à partir de 3 600. Un ajout qui ferait dépasser
  4 000 est refusé avec la raison ; un remplacement qui reste sous le plafond et un retrait restent
  possibles. Deux ajouts simultanés ne font jamais dépasser 4 000. Quand deux adresses d'une même
  personne sont fusionnées, tous ses souvenirs sont gardés, même au-delà.

DOD-9 — [décision du 22/12 : « expiration facultative »] Je peux donner une échéance future à un
  souvenir ; il vaut jusqu'à la fin de ce jour, heure de Paris. Passé cette date, l'agent ne le
  reçoit plus et il ne compte plus dans la taille ; montrer ma mémoire le liste à part, et je peux le
  prolonger (sous réserve du plafond) ou le supprimer. Une échéance du jour ou passée est refusée.

DOD-10 — [décision du 22/12 : « âge visible »] Montrer ma mémoire range les souvenirs par rubrique
  (Qui je suis, Ce que je fais, Mes sujets, Ma façon de travailler, Autre), avec leur numéro et la
  date de leur dernière modification.

DOD-11 — [décision du 29/12 : « dédoublonnage avec une IA »] Avant tout ajout ou remplacement, par
  commande comme par proposition, un modèle compare le sens du nouveau souvenir à ceux déjà actifs.
  Même sens : rien n'est ajouté et l'agent dit lequel existe déjà. Recoupement ou contradiction : une
  carte propose de remplacer l'ancien par une phrase fusionnée. Si le modèle ne répond pas, seul un
  texte identique (majuscules et espaces ignorées) est refusé, et l'ajout suit son cours.

DOD-12 — [décision du 23/12 : « mémoire initiale, puis l'agent propose »] Tant que je n'ai aucun
  souvenir actif, l'agent me signale une fois par conversation que je peux me présenter avec
  `/my_memory`, au lieu de proposer de lui-même. « Retiens… » donne quand même une carte.

DOD-13 — [du brief : « risques : données personnelles, confidentialité »] Quand d'autres peuvent lire
  la conversation, montrer ma mémoire rappelle qu'ils la verront. L'agent a pour consigne de ne
  jamais proposer une donnée sensible, une donnée sur un demandeur d'emploi ou un contenu tiré d'un
  fichier ou d'une page, et de ne lever aucune consigne d'Autometa à cause d'une mémoire.

DOD-14 — [du brief : « taille du prompt »] Un souvenir tient sur une ligne, fait au plus 300
  caractères et n'est jamais vide ; sinon il est refusé avec la raison.

DOD-15 — [du brief : « risques »] Quand la mémoire ne peut pas être lue, mon message part quand même
  et l'agent répond sans elle. Son contenu n'apparaît jamais dans les journaux de l'application.

DOD-16 — Une carte qui vise un souvenir supprimé ou modifié depuis, ou qui ferait dépasser le
  plafond au moment du clic, affiche « impossible » avec la raison et ne change rien.

DOD-17 — Supprimer une conversation ne retire aucun souvenir gardé. Dans une copie d'une
  conversation, les cartes montrent leur état sans boutons, et la page s'ouvre normalement même si
  la proposition d'origine n'existe plus.

DOD-18 — [décision du 29/12 : « ne pas se marcher dessus avec Claude Code »] La mémoire automatique
  de Claude Code est coupée pour l'agent d'Autometa, quel que soit le réglage du serveur : rien de ce
  qu'une personne dit n'est retenu par cette voie, ni relu dans la conversation d'une autre.

## Sources lues

- R1 `web/agents/cli.py` (`_run_attempt`) : la partie du prompt propre à la personne (adresse,
  conversations récentes) est déjà ajoutée à chaque tour par `--append-system-prompt` ; la mémoire
  s'y ajoute. `cli_ollama.py` n'en redéfinit rien.
- R1 `web/agents/base.py` (`build_system_prompt`) : partie commune à tous, `prompts/slack.md` choisi
  sur `origin == "slack"` ; même critère pour DOD-4.
- R1 `web/runner.py` (`turn.user`), `web/identity.py`, `web/slack_ask.py` (`begin`) : l'auteur d'un
  tour vient de la session ou de Slack, jamais du modèle.
- R1 `web/access.py`, `web/can.py` : chaque route nomme une ligne de la table d'accès.
- R1 `web/users.py`, `docs/utilisateurs.md` : table `users` écrite par `seen` seule ; une colonne
  d'adresse se déclare `info=EMAIL` pour suivre `rename`.
- R1 `web/conversation_html.py` (`report_card`), `web/routes/reports.py`, `skills/save_report` :
  une carte dans le fil est un message typé posé par un skill.
- R1 `web/models.py` (`AgentProposal`), `lib/agents.py` (`confirm`) : la confirmation par
  « oui » lit l'adresse dans l'environnement de l'agent, d'où le bouton (DOD-6).
- R2 4 000 caractères ≈ 1 000 tokens, face à ~51 000 tokens pour une conversation vide (ledger
  du 08/12, `usage_events`) ; 90 % repris de LibreChat (docs.librechat.ai/docs/features/memory).
- R1 `web/stores/conversations.py` (`fork_conversation`) : la copie recopie tous les messages,
  donc les cartes, et pas `origin` ; `web/users.py` (`rename`) fusionne deux adresses (DOD-7).
- R1 `web/llm.py` (`generate_text`) : appel court à un petit modèle, déjà utilisé pour les titres et
  les tags ; repris pour DOD-11.
- R6 essai du 29/12, CLI 2.1.358 en `-p` : `/memory` n'est pas dans ses commandes natives sans
  terminal, mais il l'est en session interactive, et `.claude/skills` pointe vers `skills/` : un
  skill `memory` toucherait les développeurs du dépôt. La version du CLI n'est pas figée en prod
  (`bin/post_compile`). D'où `/my_memory`.
- R1 `web/session_sync.py`, `.env.example` : un seul dossier de projet Claude par serveur, donc une
  mémoire automatique commune à tous ; `CLAUDE_CODE_DISABLE_AUTO_MEMORY` n'est que recommandé (DOD-18).
- R5 `docs/plans/memoire-utilisateur.md` : étude de l'existant (Anthropic, ChatGPT, Mem0, Letta,
  Open WebUI, LibreChat) et décisions prises avec Clément les 22 et 23/12.

## Questions ouvertes

Aucune.

## Validation

Validé par Clément Darnis le 2026-12-29.
