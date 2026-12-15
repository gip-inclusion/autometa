# Tickets des PM au modèle choisi — conception

## Intention

Les PM veulent créer depuis Autometa des tickets du Backlog unifié **au format qu'ils utilisent déjà**,
nourris par le contexte produit et code, et relus avant d'être proposés. Aujourd'hui `draft_ticket`
(#271) impose un format unique, celui d'Autometa ; or chaque PM a le sien, et ces formats sont soignés
(rubriques fixes, cases à cocher, espaces Réunions et Recette). Un ticket « comme bon lui semble » est
réécrit à la main, donc le skill sert peu (5 tickets sur 71 créés par l'intégration entre le 18/11 et
le 02/12).

C'est le premier cas d'un « contexte pré-paramétré » : si le test convainc, la logique sera
généralisée plus tard (bibliothèque de skills, mémoire par utilisateur), pas ici.

Sources du besoin : entretien de la CPO (page Notion « Personnaliser autometa en fonction des
utilisateurs »), weekly GIP du 02/12, réunion avec deux PM le 10/12.

## Ce que veut le PM, dans ses mots

- « Je lance le skill créer ticket, on me demande quel modèle je veux. » Avec un modèle donné dans la
  demande, pas de question.
- Un modèle, c'est **n'importe quelle page Notion** : un modèle de la base Backlog, une page « mon
  format », ou un ticket exemplaire.
- Le ticket créé garde ses espaces **Réunions** et **Recette** utilisables.
- Être challengé sur les propriétés : pizza team, épic, statut, type, et le champ où il s'inscrit — ne
  pas se retrouver responsable d'un ticket qui n'est pas le sien.
- Un ticket court : un dev ne lit pas un texte verbeux qui sent l'IA.
- Pas de proactivité : un PM sait pourquoi il ouvre Autometa.

## Objectifs

1. **Choix du modèle** : sans modèle dans la demande, le skill propose les modèles de la base Backlog,
   « coller le lien d'une page », ou « Format Autometa (sans modèle) », et demande. Un lien collé ou un
   nom de modèle dans la demande vaut choix.
2. **Ticket au modèle** : le ticket est créé **à partir de la page choisie**, par Notion lui-même — d'où
   rubriques, encadrés, cases à cocher et vues liées (Réunions, Recette) identiques — puis le skill
   remplit les rubriques que l'entrée permet de remplir.
3. **Propriétés proposées** : les valeurs possibles sont lues à la volée dans le schéma de la base ; pour
   chaque propriété qu'un PM remplit à la création, le skill propose la ou les meilleures valeurs d'après
   l'entrée, avec une raison courte. Le PM valide ou corrige.
4. **Relecture distincte** : avant de montrer le ticket, un sous-agent qui n'a pas rédigé le relit contre
   les règles communes et la page modèle, et rend la liste des écarts ; l'agent corrige, puis propose.
5. **Contexte code** : quand l'entrée décrit un comportement existant d'un produit dont le dépôt est
   public (skill `github`), l'agent peut le vérifier dans le code et le citer en source. Il n'en tire
   jamais de solution.

## Non-objectifs

- Bouton, raccourci d'interface ou commande `/` : le skill se déclenche par la demande en langage
  naturel.
- Proactivité (le ticket Notion n° 3325 « Rendre le skill de création de ticket plus proactif » ne
  correspond plus au besoin des PM ; à requalifier hors de ce chantier).
- Retenir les modèles d'un PM d'une conversation à l'autre (début de mémoire par utilisateur) : le PM
  recolle le lien.
- Lire le contenu des bases centrales derrière les vues liées (Réunions, Recette) : elles ne sont pas
  partagées avec l'intégration.
- Pages projet ou épic, découpage d'un épic en US, skill « good morning », saisie vocale.

## Anti-objectifs (échec même si « ça marche »)

- Un second skill de ticket concurrent de `draft_ticket`.
- Un ticket qui invente une solution, ou remplit une rubrique de suivi (Recette, Réunions, Démo) avec
  du contenu supposé.
- Un ticket plus long que ce qu'écrirait le PM.
- Une écriture dans le Backlog sans accord explicite (`--go`).
- Une donnée personnelle (nom, e-mail, compte de test) dans le dépôt, ses exemples ou ses tests.

## Contraintes

- `draft_ticket` reste le seul skill ; `lib/backlog_creation.py` le seul chemin d'écriture, avec ses
  garde-fous (statuts proposables, ni Priorité ni Estimation, relation refusée, doublon récent).
- Le format actuel d'Autometa reste disponible (« sans modèle ») et son chemin de création inchangé.
- Aucune zone critique touchée.

## Ce qu'a montré l'essai (15/12, base bac à sable « Backlog test »)

- **N'importe quelle page sert de modèle** : `POST pages` avec `template: {type: template_id,
  template_id: <id de page>}` accepte un modèle de la base Backlog **et** une page ordinaire (un ticket),
  même rattachés à une autre base. Contenu appliqué en 1 seconde environ, blocs identiques.
- **Les vues liées suivent** : « Espace réunions » arrive comme vue liée vers la base centrale ;
  « Espace recette » comme dans le modèle. Une copie bloc à bloc, elle, les perd (l'API ne crée pas de
  vue liée, ni de base dans un titre repliable) — d'où le choix de laisser Notion appliquer la page.
- **Les propriétés passées à la création l'emportent** sur celles que pose le modèle (Statut demandé
  gardé, Statut du modèle ignoré).
- **Remplir** : insertion sous un titre avec `position: {type: after_block}` et retrait du bloc d'aide
  (`DELETE blocks/{id}`) fonctionnent.
- Les modèles de la base Backlog sont listés par `GET data_sources/{id}/templates`.

## Approches considérées

| | Approche | Verdict |
|---|---|---|
| **Retenue** | La page choisie (modèle Backlog ou page quelconque) est appliquée par Notion à la création, puis remplie | Un seul chemin ; fidélité totale, vues liées comprises ; marche pour les deux formats observés |
| Écartée | Copie bloc à bloc de la page | Perd les espaces Réunions et Recette (vues liées) : friction sur chaque ticket |
| Écartée | Catalogue de modèles dans le dépôt | Chaque changement = PR ; dérive avec Notion ; espaces perdus |

## Comment ça marche (décidé)

1. **Choix** : liste des modèles de la base Backlog (lue avec le contexte des équipes, même fraîcheur de
   30 heures) + lien collé + « sans modèle ». Le choix est porté par le brouillon (`template`).
2. **Lecture de la page modèle** : le skill en tire les rubriques (titres), leur texte d'aide et les
   blocs de suivi (vues liées, cases à cocher, rubriques Recette, Réunions, Démo).
3. **Rédaction** : l'entrée est triée comme aujourd'hui, puis répartie dans les rubriques. Rubrique sans
   matière : laissée telle quelle. Rubrique de suivi : jamais remplie. Case à cocher : jamais cochée.
4. **Propriétés** : valeurs possibles lues dans le schéma ; proposition justifiée pour Pizza team,
   Epic, Statut (proposables), Type, Squad(s) bizdev, Label, Documentation à maj, Figma et le champ de
   l'auteur (POM, UX, Développeurs, Contributeurs). Jamais Priorité ni Estimation ; ni champs calculés
   (Mission, Mobilisation, dates) ; ni personnes autres que l'auteur. Les valeurs acceptées sont
   passées à la création et l'emportent sur celles du modèle ; un POM prérempli qui n'est pas l'auteur
   est signalé.
5. **Relecture** : sous-agent avec une consigne dédiée (règles communes, rubriques de la page modèle,
   entrée d'origine) ; écarts corrigés avant la proposition.
6. **Création** (`create --go`) : page créée avec le modèle et les propriétés, attente de l'application,
   puis contenu inséré rubrique par rubrique et texte d'aide remplacé retiré. Sans modèle : chemin
   actuel.

## Choix faits par l'agent (à vérifier)

- **Ce qui n'a pas de rubrique dans le modèle** : les questions ouvertes, les idées techniques évoquées
  et les sources n'ont pas toujours de place dans un modèle. Elles sont ajoutées à la fin, sous « À
  trancher », « Pistes techniques évoquées » et « Sources », seulement si elles ont du contenu : rien
  n'est perdu, et rien n'est glissé dans la rubrique de solution comme si c'était décidé. La rubrique de
  solution du modèle suit les règles de l'actuel « Attendu ». La limite de 150 mots de prose vaut pour
  l'ensemble.
- **Ticket exemplaire pris comme modèle** : son contenu est copié par Notion. Le skill garde titres,
  cases à cocher (décochées), vues liées et rubriques de suivi vides, et remplace le reste ; il le dit
  au PM. Une page « squelette » reste la forme recommandée.
- **Formats pour la vérification** : le modèle Insertion par l'emploi (avec ses vues liées) et un ticket
  au format Mise en relation.
- **Écritures multiples** : tout est vérifié avant la première écriture ; un échec après la création de
  la page donne le lien et dit ce qui manque.

## Laissé au constructeur

- Le repérage des rubriques et des blocs de suivi dans une page, et sa représentation.
- Le format du brouillon pour un ticket au modèle (contenu par rubrique), vérifié par `create` sans
  `--go`.
- Écrire dans l'encadré vide qui suit un titre (cas du modèle Insertion) ou sous le titre.
- La place du marqueur `:autometa:`.
- L'attente de l'application du modèle (délai, essais).
- La consigne de relecture et le format des écarts rendus.

## Vérification attendue

`make test`, `make lint` ; attestations paved road ; un brouillon sur un vrai besoin PM pour chacun des
deux formats, montré à l'auteur du chantier sans `--go` ; création réelle dans « Backlog test » ; puis
test par les PM.
