# Utilisateurs

La table `users` garde une ligne par personne : son adresse en minuscules (la clé), son nom, son identifiant Slack,
sa première et sa dernière visite. Elle est écrite par une seule fonction, `web.users.seen`, appelée à chaque requête
du site et à chaque demande Slack admise. Une identité de système (`…@autometa`, `admin@localhost`, une valeur sans
`@`) n'y entre pas.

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

Chaque conversation porte un réglage, `conversations.access` :

| Valeur | Lit | Écrit |
|---|---|---|
| `shared` (par défaut) | tout le monde | sa propriétaire |
| `open` | tout le monde | tout le monde |
| `restricted` | sa propriétaire, les admins | sa propriétaire |

La règle vit dans `web/access.py` (voir « Qui peut faire quoi » plus bas). Les gestes d'écriture y passent,
depuis le site comme depuis Slack, et la lecture d'une conversation aussi : sa page, son flux, ses pièces jointes,
sa copie, son signalement. Les listes et les recherches ne la suivent pas encore.

Sa propriétaire ouvre une conversation, ou en réserve à nouveau l'écriture, depuis le menu de la conversation.
`restricted` existe dans la règle, mais la page ne la propose pas : les listes ne la suivent pas encore.

La copie d'une conversation `restricted` est `restricted` elle aussi ; toute autre copie prend le réglage par défaut.

Un admin (`ADMIN_USERS`, lue par `access.is_admin`) supprime, relance et épingle ; il n'écrit pas dans la
conversation d'un autre. Sa relance rejoue la dernière question au nom de la personne qui l'a posée, ou de la
propriétaire quand son auteur n'est pas connu. Elle est refusée quand cette personne ne peut plus écrire dans la
conversation : le réglage a changé depuis sa question, ou la conversation est la copie d'une autre personne.

Une conversation venue de Slack naît ouverte : toute personne admise la relance depuis son fil ou depuis le site.
Dès que sa propriétaire y écrit depuis le site, ou en change le réglage, l'écriture lui est réservée ; elle peut la
rouvrir.

Un message écrit pendant un tour, le sien ou celui d'une autre personne, attend sa fin, que la page ait su ou non
qu'un tour tournait ; une page au repos apprend en quelques secondes qu'un tour a commencé. Arrêter vise le tour
que la page montre : s'il vient de finir, celui de la personne suivante continue. Quand le tour finit
proprement, les messages en attente partent d'eux-mêmes dans l'ordre où ils ont été envoyés, un tour par personne,
joué en son nom ; les autres lecteurs voient qui attend et combien de messages, jamais leur texte. Un arrêt, une
erreur, une limite ou un redémarrage rendent chaque message à la barre de saisie de son auteur, comme l'est, sans
partir, celui d'une personne qui ne peut plus écrire. Si elle perd ce droit alors que son message est
déjà parti et que son tour attend encore de se jouer, ce tour ne se joue pas et la file passe à la personne suivante.

## Qui peut faire quoi

Tout se lit dans `web/access.py` : une table `RULES` dont chaque ligne associe un geste sur une chose à qui peut le
faire.

| Qui | Sens |
|---|---|
| `everyone` | sans session : les seules pages de connexion |
| `signed_in` | toute personne connectée |
| une condition (`can_write`, `owner_or_admin`, `admin`…) | la personne, et pour certaines l'objet |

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
- Les listes filtrent au lieu de refuser : `access.readable_by` est la forme SQL de `can_read`, qu'aucune liste
  n'applique encore.

