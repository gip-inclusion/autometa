# Utilisateurs

La table `users` garde une ligne par personne : son adresse en minuscules (la clé), son nom, son identifiant Slack, sa
première et sa dernière visite. Elle est écrite par `web.users.seen`, appelée à chaque requête du site et à chaque
demande Slack admise. Une personne qu'on apprend sans qu'elle soit venue (ajoutée à une conversation depuis un fil
Slack) y entre par `web.users.heard_of`, sans date de visite, jusqu'à son premier passage. Une identité de système
(`…@autometa`, `admin@localhost`, une valeur sans `@`) n'y entre pas.

L'admin n'est pas dans la table : il reste dans la variable `ADMIN_USERS`.

## Colonnes d'adresse

Les autres tables portent l'adresse d'une personne sans clé étrangère vers `users` : elles portent aussi des
identités de système. Une colonne d'adresse se déclare dans `web/models.py` par `info=EMAIL`. Un test échoue quand une
colonne au nom d'identité (`user_id`, `…_email`, `…_by`, `…_user`, `author`, `owner`) n'est pas déclarée ; une colonne
de ce nom qui ne porte pas d'adresse se déclare par `info={"email": False}`.

## Changer l'adresse d'une personne

```bash
python -m web.users rename ancienne@exemple.fr nouvelle@exemple.fr
```

La commande remplace l'adresse dans `users`, dans chaque colonne déclarée et dans les messages en attente, en une
transaction, et affiche le nombre de lignes touchées par colonne. Si la personne est déjà revenue sous sa nouvelle
adresse, les deux lignes de `users` n'en font plus qu'une. Le texte des messages n'est pas touché. Rejouée, elle ne
change plus rien.

La même commande corrige une valeur qui n'est pas une adresse, par exemple une partie locale restée seule dans
`dashboards.first_author_email`.

## Reprendre noms et identifiants depuis Slack

```bash
python -m web.users fill-from-slack '[["<empreinte>", "<identifiant Slack ou null>", "<nom>"], …]'
```

La liste se lit aussi sur l'entrée standard. Chaque entrée porte l'empreinte SHA-256 de l'adresse en minuscules, pas
l'adresse. La commande ne remplit que des champs vides et ne crée personne ; rejouée, elle ne change rien. La liste
se construit hors du dépôt et n'y entre pas.

## Qui lit et qui écrit une conversation

Chaque conversation porte un réglage, `conversations.access`, et des membres : sa propriétaire, et les personnes
de la table `conversation_members`.

| Valeur | Mot affiché | Lit | Écrit |
|---|---|---|---|
| `shared` (par défaut) | Visible | tout le monde | ses membres |
| `open` | Ouvert | tout le monde | tout le monde |
| `restricted` | Privé | ses membres, les admins | ses membres |

La règle vit dans `web/access.py` (voir « Qui peut faire quoi » plus bas). Les gestes d'écriture y passent,
depuis le site comme depuis Slack, et la lecture d'une conversation aussi : sa page, son flux, ses pièces jointes,
sa copie, son signalement. Les listes, les recherches et ce qui sort d'Autometa la suivent aussi : voir
« Conversations privées » plus bas.

Le bouton de partage, en haut de la conversation, dit le réglage et ouvre le panneau : le réglage, puis les membres.
Tout lecteur l'ouvre ; seule la propriétaire y change quelque chose.

On devient membre de trois façons :

- la propriétaire ajoute une personne connue de `users`, par le champ du panneau ;
- la propriétaire écrit `@` suivi du prénom d'une personne dans un message : la personne devient membre à l'envoi, et
  une ligne propose d'annuler. Le prénom désigne une personne quand elle est seule à le porter ; sinon c'est la
  partie locale de son adresse ; si ce mot-là est pris aussi, la personne s'ajoute par le champ. La mention d'une
  autre personne que la propriétaire n'ajoute personne ;
- on écrit dans la conversation, ce qui suppose qu'elle soit ouverte, depuis le site ou depuis son fil Slack.

Un membre écrit quel que soit le réglage : refermer une conversation ouverte ne retire l'écriture à aucune personne
qui y a écrit. La propriétaire retire un membre ; un membre se retire lui-même (« Quitter »). Une copie n'emporte
pas les membres. Chacun retrouve les conversations dont il est membre sous « Partagées avec moi ».

Le fil garde une ligne à chaque arrivée (« Noa Bernard a rejoint la conversation. ») et à chaque départ (« … ne
fait plus partie de la conversation. »), visible de tout lecteur : un message de type `member_joined` ou
`member_left`, qui porte l'adresse de la personne. Ce n'est ni une question ni une réponse : l'agent ne la reçoit
pas, elle ne titre rien, et une copie ne la reprend pas.

Le réglage et les membres se changent aussi hors d'une requête, par les fonctions de `web/sharing.py`
(`set_access`, `add_member`, `remove_member`, `leave`, `members`) : chacune prend la conversation et l'adresse de qui
agit, et juge elle-même sa ligne de la table. Donnée d'une session, elle prend part à sa transaction : plusieurs
gestes se font alors ensemble, ou pas du tout.

L'agent passe par elles, avec le skill `conversation_sharing` : il agit au nom de la personne pour qui tourne le
tour, et n'a donc que ses droits. Il lit pour elle ce qu'elle lit sans être admin ; une conversation privée qu'elle
ne lit pas lui est dite introuvable, et le partage d'une conversation privée ne se lit et ne se change que depuis
elle-même. Chaque changement est d'abord une proposition, que l'agent montre à la personne ; il ne se fait qu'après
son oui, au tour qui suit. C'est l'agent qui lit ce oui ; le code vérifie que c'est la même personne qui répond, dans
la même conversation, au tour qui suit la proposition, et que celle-ci n'a pas déjà servi. Le changement se fait en
une transaction, en entier ou pas du tout. « Les membres d'un fil Slack » sont les membres à part entière de
l'espace qui ont écrit dans le fil d'un canal public ; un fil de canal privé n'est jamais lu. Une personne du fil
qu'Autometa ne connaît pas est enregistrée au moment du oui, sans date de visite (`users.heard_of`). C'est une
garde, pas une barrière : l'agent contrôle son propre environnement.

Une conversation `restricted` ne se duplique pas, par personne, pour l'instant ; toute autre copie prend le réglage
par défaut.

Un admin (`ADMIN_USERS`, lue par `access.is_admin`) supprime, relance et épingle ; il n'écrit pas dans la
conversation d'un autre, n'en change ni le réglage ni les membres. Sa relance rejoue la dernière question au nom
de la personne qui l'a posée, ou de la propriétaire quand son auteur n'est pas connu. Elle est refusée quand cette
personne ne peut plus écrire dans la conversation : elle en a été retirée, ou la conversation est la copie d'une
autre personne.

Une conversation venue d'un canal public de Slack naît ouverte : toute personne admise la relance depuis son fil ou depuis le site, et
en devient membre. Dès que sa propriétaire y écrit depuis le site, elle passe à « Visible » ; elle peut la rouvrir.

Un message écrit pendant un tour, le sien ou celui d'une autre personne, attend sa fin, que la page ait su ou non
qu'un tour tournait ; une page au repos apprend en quelques secondes qu'un tour a commencé. Arrêter vise le tour
que la page montre : s'il vient de finir, celui de la personne suivante continue. Quand le tour finit
proprement, les messages en attente partent d'eux-mêmes dans l'ordre où ils ont été envoyés, un tour par personne,
joué en son nom ; les autres lecteurs voient qui attend et combien de messages, jamais leur texte. Mettre un message
en attente, c'est écrire : son auteur devient membre aussitôt, et refermer la conversation pendant qu'il attend ne
l'empêche pas de partir. Un arrêt, une erreur, une limite ou un redémarrage rendent chaque message à la barre de
saisie de son auteur, comme l'est, sans partir, celui d'une personne qui ne peut plus écrire : la propriétaire l'a
retirée des membres, ou elle s'est retirée elle-même, et la conversation n'est pas ouverte. Si elle perd ce droit alors que son
message est déjà parti et que son tour attend encore de se jouer, ce tour ne se joue pas et la file passe à la
personne suivante.

## Conversations privées

Une conversation `restricted` (« Privé ») n'est lue que par ses membres. Rien d'elle n'arrive à une autre personne :

- **Sur le site** : ni dans la vue des conversations, ni dans la recherche, ni dans les comptes de tags et
  d'auteurs, ni dans les conversations similaires, ni parmi les épingles et les favoris de l'accueil. Dans la vue,
  ses lignes portent un cadenas.
- **Par son lien** : une page de refus (403), qui ne dit ni son titre ni à qui elle est. Le bouton « Demander
  l'accès » envoie un message direct Slack à sa propriétaire, une fois par jour et par personne, en production
  seulement ; la propriétaire ajoute la personne par le panneau.
- **Pendant un tour, ou page ouverte** : le flux s'arrête pour qui perd la lecture (la conversation devient
  privée, ou la personne en est retirée), et sa page laisse place au refus : aussitôt pendant un tour, en quelques
  secondes sinon.
- **Hors du site** : un lien collé dans Slack reçoit une carte d'une ligne, un cadenas et « Conversation privée »,
  sans titre ni volet (une carte posée avant qu'elle devienne privée garde son extrait jusqu'à ce que quelqu'un
  l'actualise, comme les réponses déjà postées dans un fil) ; un signalement va au canal d'alerte
  sans titre ni raison ; le suivi des échecs et les propositions de tags, que toute personne connectée lit par
  `/api/query`, n'en gardent ni titre ni extrait ; l'outil d'historique de l'agent ne la relit pas pour qui n'en est
  pas membre.

Dans une conversation privée, la propriétaire qui écrit `@` suivi du prénom d'une personne en fait un membre,
comme ailleurs : cette personne lit alors la conversation.

Ce qu'elle publie reste visible de tous : rapports, tableaux de bord, fichiers sous `/interactive/`, pages Notion.
Ses pièces jointes suivent le réglage.

Un admin lit toute conversation par son lien, sans y écrire (« Lecture en tant qu'admin. »). Les listes ne lui
montrent les conversations privées des autres que s'il coche « Toutes les conversations » dans la vue des
conversations, recherche comprise ; ailleurs (conversations similaires, outil d'historique), il voit ce qu'il
verrait sans être admin.

Dans Slack, une conversation demandée dans un canal privé naît privée, et ceux qui voient le canal à cet instant
en deviennent membres, sous une seule ligne du fil (« Les membres du canal Slack ont rejoint la conversation. ») ;
qui rejoint le canal ensuite est ajouté à la main. Dans un message direct ou une
conversation de groupe, elle naît privée pour la seule personne qui demande. Le fil d'un canal privé n'est jamais
lu. Si la propriétaire rend privée une conversation née dans un canal public, ses réponses suivantes ne vont plus
dans le fil : le message y renvoie à Autometa.

La réponse d'une conversation privée n'est postée dans son fil que si Slack dit à cet instant que le canal est privé
ou un message direct ; sinon, Slack injoignable compris, le message y renvoie à Autometa. Postée, ceux qui voient ce
fil la lisent dans Slack sans être membres de la conversation, qu'ils aient rejoint le canal ensuite, que la
propriétaire les ait retirés, ou qu'ils soient les autres personnes d'une conversation de groupe. Les membres sont
fixés à la création ; Slack n'est pas suivi.

L'outil d'historique de l'agent ne relit une conversation privée, et n'en cite le titre, que dans une conversation
privée que la personne du tour lit seule : ce qu'il écrit reste dans la conversation où il tourne.

Ce n'est pas une barrière contre l'agent lui-même, qui a la base à sa portée, ni contre un tableau de bord servi
sous `/interactive/`, dont le code tourne au nom de qui l'ouvre.

## Mémoire

Chaque personne a une mémoire : des souvenirs d'une phrase, dans la table `memories`, que l'agent reçoit à chacun de
ses messages sur le site. Les règles vivent dans `web/memories.py`, les consignes de l'agent dans `prompts/memory*.md`.

- **Seule la personne écrit dans sa mémoire.** Un message qui commence par `/my_memory` écrit directement, par le skill
  du même nom ; le reste passe par une carte (table `memory_proposals`, message de type `memory_proposal`) qu'elle
  garde ou ignore. Un admin n'y a pas plus de droit.
- **Le texte d'une carte n'est montré qu'à la personne concernée.** Les autres lecteurs de la conversation n'en voient
  que l'état.
- **Une conversation née sur Slack n'a pas de mémoire**, même reprise sur le site.
- **Taille** : 300 caractères par souvenir, 4 000 en tout, avertissement à partir de 3 600. Un souvenir échu ne compte
  plus et n'est plus transmis. Deux adresses fusionnées par `rename` gardent tous leurs souvenirs, même au-delà.
- **Doublons** : un modèle compare le sens de chaque nouveau souvenir à ceux qui valent. S'il ne répond pas, seul un
  texte identique est refusé.
- **Journaux** : le contenu de la mémoire n'y entre pas. Une erreur de base de données qui le citerait n'y laisse que
  son nom ; l'alerte d'un tour qui échoue nomme les derniers événements de l'agent sans les citer (la conversation se
  relit par son identifiant), et Sentry ne reçoit plus les variables de la pile d'appels.
- La mémoire automatique de Claude Code, commune à toutes les personnes d'un serveur, est coupée par le code.

## Qui peut faire quoi

Tout se lit dans `web/access.py` : une table `RULES` dont chaque ligne associe un geste sur une chose à qui peut le
faire.

| Qui | Sens |
|---|---|
| `everyone` | sans session : les seules pages de connexion |
| `signed_in` | toute personne connectée |
| une condition (`can_write`, `is_guest`, `owner_or_admin`, `admin`…) | la personne, et pour certaines l'objet |

- **Chaque route nomme une ligne**, sur sa propre ligne de déclaration : `dependencies=[can("write", "conversation")]`
  (`web/can.py`). La règle est jugée avant le code de la route.
- **Une route qui ne nomme aucune ligne ne répond à personne**, et `tests/test_login.py` échoue ; une ligne que
  plus aucune route ne nomme le fait échouer aussi.
- **Un refus est un 403** qui dit « vous n'avez pas accès », sans dire à qui est l'objet. Une chose qui n'existe pas
  reste « introuvable » : c'est la route qui le dit.
- **`signed_in` sur un geste qui écrit ou supprime est une dette visible** : supprimer un rapport, lancer une
  tâche planifiée, publier un tableau de bord sont ouverts à toute personne connectée. Changer une ligne de la
  table suffit à les resserrer.
- Le magasin et Slack, qui jugent hors de toute requête, appellent les mêmes fonctions (`access.can_write`…).
- Les listes filtrent au lieu de refuser : `access.readable_by` est la forme SQL de `can_read`. Chaque fonction du
  magasin qui liste, cherche ou compte des conversations exige ce filtre en argument.

