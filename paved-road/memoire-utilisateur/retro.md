# Rétro — memoire-utilisateur

Le défaut le plus grave a été trouvé au smoke, avec un vrai agent, alors que tous les tests étaient verts et que
la lentille n'avait plus de bloqueur : Claude Code rejouait à chaque reprise le prompt système du premier message,
donc la mémoire d'une personne partait avec le message d'une autre. Les tests lisaient la commande lancée par
Autometa, pas ce que le CLI en fait. Le test ajouté vérifie l'option qui coupe ce rejeu ; seul un essai avec le
vrai CLI prouve qu'elle agit.

Ce qui a frotté :

- Le smoke avec un vrai agent en local charge aussi les hooks du dépôt : un fichier mal formaté dans l'arbre a
  poussé les agents de test à vouloir le corriger. Committer avant de lancer le smoke.
- Le serveur local se recharge à chaque fichier Python modifié et coupe les requêtes en cours.
- `smoke.py verify` refuse tout binaire non suivi, même étranger à la passe.
- `advance` lit l'adresse du stockage dans `.env` : une variable exportée dans le terminal ne suffit pas.
- Deux critères reposent en partie sur des consignes données au modèle (DOD-12, DOD-13) : leurs tests vérifient que
  la consigne est transmise, pas qu'elle est suivie.

Coût : non mesuré par l'agent (`/cost` n'est pas accessible depuis la session).
