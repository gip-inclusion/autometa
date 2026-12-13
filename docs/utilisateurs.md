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

La règle vit dans `web/access.py`, sous deux formes qui disent la même chose : des fonctions sur une conversation
en main, et un filtre SQL pour les listes. Les gestes d'écriture y passent, depuis le site comme depuis Slack ;
valider et abandonner une édition de fiche n'ont pas encore de contrôle. À un geste d'écriture, une conversation
qu'on ne peut pas lire répond comme une conversation qui n'existe pas.

Sa propriétaire ouvre une conversation, ou en réserve à nouveau l'écriture, depuis le menu de la conversation.
`restricted` existe dans la règle, mais la page ne la propose pas : les lectures ne la suivent pas encore.

Un admin (`ADMIN_USERS`, lue par `access.is_admin`) supprime, relance et épingle ; il n'écrit pas dans la
conversation d'un autre.

Une conversation venue de Slack naît ouverte : toute personne admise la relance depuis son fil ou depuis le site.
Dès que sa propriétaire y écrit depuis le site, ou en change le réglage, l'écriture lui est réservée ; elle peut la
rouvrir.

Dans une conversation ouverte, un message écrit pendant le tour d'une autre personne attend la fin de ce tour, puis
revient dans la barre de saisie de son auteur, qui le renvoie.
