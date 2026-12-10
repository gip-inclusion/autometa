# Relais invisible du contexte d'une conversation

Statut : option A validée le 02/12/2026, avec un message d'attente dans la page. Seuil de production proposé : 30 %.

## Intention

Garder l'agent dans sa zone de qualité sur les longues conversations. Au seuil, il repart d'un résumé de
reprise au lieu de traîner tout l'historique. L'utilisateur garde sa conversation, son URL et son
historique affiché ; il voit une réponse parfois plus longue, et une ligne d'attente qui dit pourquoi.

**Réussi si** : après le relais, l'agent sait ce qui a été demandé, décidé, écarté, produit et laissé en
attente ; rien de technique n'apparaît dans la page, les exports, la recherche ou Slack ; un relais raté
laisse la conversation continuer comme aujourd'hui.

**Hors périmètre** : la refonte du runner, le rattrapage multi-moteurs, le skill session-relay. Le runner (zone
critique) ne change que pour noter le début et la fin du résumé et journaliser son issue.

## Recommandation

Utiliser la compaction du CLI Claude Code, déclenchée à 30 % de la fenêtre et guidée par nos consignes.

- **Le seuil** : `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`, réglage documenté du CLI, en pourcentage de la fenêtre.
- **Le résumé** : un hook `PreCompact` fournit nos consignes. Il est passé au CLI par l'application, pas par
  `.claude/settings.json` : il ne se déclenche donc pas dans les sessions de développement du dépôt.
- **L'attente** : sous « Autometa réfléchit… », une ligne dit que la conversation est longue, qu'Autometa fait le
  point et que cela prend un peu plus de temps. Elle disparaît avec la réponse et n'entre pas dans le fil.
- **Le moteur de secours** garde son comportement actuel : sa fenêtre est différente et n'a pas été mesurée.

C'est bien un hook, comme demandé. Deux écarts avec la demande :

1. La session garde son identifiant ; c'est son contexte qui repart du résumé. L'effet est le même, et
   l'état par moteur, la copie de conversation et la synchronisation S3 n'ont pas à changer.
2. La coupe a lieu dès que le seuil est franchi, parfois au milieu d'une réponse. L'agent ne choisit pas son
   moment, contrairement à session-relay. Les derniers échanges sont conservés et la tâche continue.

## Options comparées

| | A. Compaction native guidée (recommandée) | B. Session neuve gérée par le runner | C. `/compact` lancé par le serveur |
|---|---|---|---|
| Principe | Seuil et hook donnés au CLI | Résumé écrit sur une copie de la session, stocké en base, injecté dans une session neuve | Commande lancée entre deux tours, même session |
| Code | Faible, autour du lancement du CLI | Important, dans le runner et l'état par moteur | Moyen |
| Moment de coupe | Au seuil, y compris en plein tour | Entre deux tours | Entre deux tours |
| Tour très long | Couvert | Non couvert, filet natif nécessaire | Non couvert, filet natif nécessaire |
| Concurrence, copie, S3 | Rien de neuf | À traiter cas par cas | Un processus de plus à ordonner |
| Appui sur le CLI | Réglage et hook documentés ; effet en `-p` testé, non documenté | Options documentées | `/compact` en `-p` non documenté ; son événement fait échouer notre lecture du flux |

B ne se justifie que si la mesure montre une meilleure continuité. Ce n'est pas le cas à ce stade.

## Ce qui a été mesuré

CLI 2.1.334, mode `-p`, Sonnet 5.5 (fenêtre de 1 M), le 02/12/2026. Conversation inventée de 8 tours et
236 000 tokens : périmètre, exclusions, définition choisie et définition écartée, règle d'arrondi changée en
route, chiffres, requête SQL, livrables, publication soumise à accord. Puis 12 questions de rappel, sans
outil, 2 essais par variante.

| Variante | Rappel | Durée du résumé | Contexte au tour suivant |
|---|---|---|---|
| Session intacte (référence) | complet | sans objet | 236 000 |
| `/compact` sans consignes | requête SQL reconstituée au lieu d'être recopiée, 1 essai sur 2 | 35 à 36 s | 44 000 |
| `/compact` avec consignes | un fichier lu non confirmé, 1 essai sur 2 | 26 à 28 s | 44 000 |
| Session neuve, résumé écrit par la session | complet (une requête rendue déjà adaptée au nouvel arrondi) | 30 à 31 s | 42 000 |

Deux essais ne départagent pas les variantes guidées. Ils montrent que les consignes suffisent à conserver
l'essentiel. Le plancher après relais est d'environ 44 000 tokens, et sera plus haut dans l'application : l'essai
utilisait une consigne système d'une ligne, pas `AGENT.md`.

Le mécanisme recommandé a été essayé à part :

- À 30 %, la session de 236 000 tokens n'est pas résumée ; à 20 % et 24 %, elle l'est en début de tour.
- À 27 %, la coupe tombe en plein tour, à 264 000 tokens et en 34 s. L'agent lit ensuite les fichiers
  restants et rappelle la règle d'arrondi et la condition de publication.
- Si le hook échoue, la compaction se fait sans nos consignes.
- Si le tour est annulé pendant le résumé, la session reprend avec tout son contexte.
- Les événements émis ne produisent aucun message dans la lecture actuelle du flux.
- Le résumé indique le chemin de l'ancienne transcription, que l'agent peut relire pour un détail perdu.

D'après sa documentation, le CLI compacte déjà vers 400 000 tokens sur les modèles à 1 M, y compris en `-p`,
avec ses consignes génériques. La production montre des contextes bien au-delà (voir « Production »).

### Dans l'application

Application locale, vrai CLI, Sonnet 5.5, seuil abaissé à 8 % (80 000 tokens), le 02/12/2026.

- **Continuité** : 3 conversations inventées, 3 essais chacune, 3 ou 4 relais successifs par conversation, 29 au
  total. Des règles et des chiffres changent entre deux relais. Aucun oubli ni erreur sur les 162 points contrôlés
  (chiffres, décisions, requêtes recopiées, livrables, actions en attente), sans outil au rappel. Tous les relais
  ont réussi, en 11 à 23 s.
- **Page** : la ligne d'attente s'affiche pendant le résumé, puis l'indicateur habituel reprend. Le fil ne montre
  rien de technique, y compris après rechargement.
- **Plancher** : une conversation commence vers 51 000 tokens dans l'application, avant toute question.
- **Limite** : les résumés partaient de 80 000 à 100 000 tokens. Pour 300 000, voir la mesure sur Opus plus bas.

## Réponses aux questions de design

- **Seuil.** 30 % *consommés*, en pourcentage, pour le moteur principal seulement. Cela donne 300 000 tokens
  sur une fenêtre de 1 M, cohérent avec session-relay. Sur une fenêtre de 200 000, ce serait 60 000, trop
  près du plancher de 51 000 : le relais se répéterait sans cesse. Il faudrait alors un autre pourcentage.
- **Moment.** Au franchissement du seuil. L'attente est d'environ 30 s sur Sonnet ; elle reste à mesurer sur
  le modèle de production. Une conversation abandonnée sous le seuil ne coûte rien.
- **Stockage.** Le résumé vit dans le fichier de session, synchronisé sur S3 comme le reste, jamais en base. Seuls
  le début et la fin du résumé y sont notés, en messages internes que le fil n'affiche pas, comme les nouveaux
  essais d'API.
- **Bords.** Message en file, annulation, copie, redémarrage et limite d'usage suivent les chemins actuels,
  car le relais se passe à l'intérieur d'un tour. Seule l'annulation a été essayée.
- **Coût.** Un appel de résumé par relais, sur un contexte le plus souvent en cache, puis des appels
  nettement plus petits. Cet appel n'apparaît pas dans `usage_events`.
- **Observabilité.** Chaque relais est journalisé avec la conversation, les tailles avant et après, la durée
  et l'issue.
- **Interrupteur.** `CONTEXT_RELAY_PCT`, éteinte par défaut. La vider et redémarrer l'application rend le seuil
  du CLI, sans redéployer. Les consignes du résumé et la ligne d'attente valent aussi pour ce seuil-là.

## Vérification

Faite en local le 02/12/2026, sur Sonnet 5.5 puis sur Opus 5.5, le modèle de production. Les variantes du point 2
(session intacte, compaction sans consignes) n'ont été comparées que dans le premier essai, hors application.

1. **Tests** : seuil et consignes donnés au moteur principal et pas au secours ; interrupteur ; événements de
   relais sans message visible ; journalisation du succès et de l'échec.
2. **Continuité** : 3 conversations longues inventées, 3 essais chacune, sur le modèle de production. Session
   intacte, compaction sans consignes et relais guidé, plus deux relais successifs, où les pertes
   s'additionnent. Critère : aucune erreur sur les chiffres, décisions, productions et actions en attente.
   Si le relais guidé échoue là où la session neuve réussit, rouvrir l'option B.
3. **Application réelle** : seuil abaissé en local, vrai CLI, plusieurs tours dans le navigateur ; rien ne
   s'affiche et l'agent se souvient.

## Risques

- La version du CLI n'est pas figée : un changement de ces réglages ferait revenir au comportement actuel,
  sans erreur. La journalisation des relais permet de le voir.
- Un mauvais résumé n'est pas contrôlé avant usage. L'ancienne transcription reste lisible par l'agent.

## Production

Lu le 02/12/2026 : configuration Scalingo, et `usage_events` par Metabase, en agrégats sur 60 jours.

- **Modèle** : `ANTHROPIC_MODEL=opus`, soit Opus 5.5 dans les faits, avec une fenêtre de 1 M (contexte maximal
  observé : 966 000 tokens). 30 % font donc 300 000 tokens, loin du premier appel d'une conversation (48 000 en
  médiane).
- **Conversations concernées** : environ 6 % dépassent 300 000 tokens. Elles pèsent lourd : 57 % des tokens lus le
  sont par des appels au-delà de ce seuil.
- **Comportement actuel** : des conversations montent à plus de 850 000 tokens, y compris depuis le dernier
  déploiement. Le seuil de 400 000 annoncé par la documentation du CLI ne s'observe pas.
- **Secours** : `AGENT_FALLBACK_BACKEND=cli-ollama`, que le seuil ne touche pas.

### Mesure sur Opus 5.5, au seuil de 30 %

Application locale, le 02/12/2026 : les 3 mêmes conversations inventées, 2 essais chacune, remplies par des lectures
de fichiers jusqu'à 300 000 tokens. Un résumé par conversation, parti de 302 000 tokens et arrivé à 52 000, en
19 à 24 s. Aucun oubli ni erreur sur les 108 points contrôlés, sans outil au rappel. Les résumés successifs n'ont
été mesurés que sur Sonnet 5.5.
