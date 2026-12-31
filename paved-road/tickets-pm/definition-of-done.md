# Créer un ticket du backlog au modèle choisi par le PM

## Ce que je veux

Quand je demande un ticket à Autometa, je choisis le modèle : un modèle de la base Backlog ou
n'importe quelle page Notion. Le ticket créé a la forme de cette page, Espaces Réunions et Recette
compris ; les rubriques que mes notes permettent de remplir sont remplies, rien d'inventé. Autometa me
propose les meilleures valeurs des propriétés et fait relire le brouillon avant de me le montrer.

## Ce qui devra marcher

DOD-1 — Sans page désignée, je vois la liste des modèles du Backlog, « coller le lien d'une page » et
« format Autometa (sans modèle) » ; avec un lien, je vois les rubriques de la page, celles de suivi
(Recette, Réunions, Démo) marquées comme laissées vides.

DOD-2 — Un ticket créé à partir d'une page a les mêmes rubriques, cases à cocher et Espaces Réunions
et Recette que cette page.

DOD-3 — Les rubriques nourries par mes notes sont remplies, les rubriques de suivi restent vides,
aucune case n'est cochée, et ce qui n'a pas de rubrique (questions ouvertes, pistes techniques,
sources) est ajouté en fin de ticket.

DOD-4 — Une page qui n'est pas un modèle du Backlog ne transmet pas son contenu au nouveau ticket :
restent ses titres, ses cases décochées et ses espaces liés.

DOD-5 — Les valeurs possibles d'Équipe, Épic, Statut, Type, Squad(s) bizdev, Label et Documentation à
maj sont lues dans Notion ; une valeur hors liste est refusée avant toute écriture ; les valeurs que
j'accepte remplacent celles de la page.

DOD-6 — Sans `--go`, rien n'est écrit, et la vérification montre le ticket rubrique par rubrique, ce
que la page pose et ce que le brouillon remplace.

DOD-7 — Si la création échoue après que la page existe, j'obtiens son lien et la liste de ce qui
manque, sans qu'un second ticket soit créé.

DOD-8 — Sans modèle, le ticket créé est le même qu'avant.

## Sources lues

- Conception validée : `docs/plans/2026-12-15-tickets-pm-modeles-design.md` (besoin des PM, approches,
  décisions).
- `skills/draft_ticket/`, `lib/backlog.py`, `lib/backlog_creation.py`, `lib/backlog_storage.py`,
  `lib/notion.py` (R1) : chemin actuel de création, garde-fous, contexte rangé.
- Essais d'API Notion du 2026-12-15 dans une base bac à sable (R1) : une page quelconque est acceptée
  comme modèle, contenu appliqué en 1 s environ, vues liées comprises ; les propriétés passées à la
  création l'emportent sur celles du modèle ; insertion après un titre et suppression de bloc
  fonctionnent ; l'API ne crée ni vue liée ni base dans un titre repliable.
- Schéma du Backlog unifié lu le 2026-12-15 (R1) : propriétés et options remplissables.

## Questions ouvertes

Aucune.

## Validation

Validé par CD le 2026-12-15.
