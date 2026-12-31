---
name: draft_ticket
description: Rédiger un ticket du Backlog unifié à partir de notes, d'un vocal transcrit, d'un fil Slack ou d'un lien Figma, au modèle choisi par l'auteur (modèle du Backlog ou page Notion) ; le faire relire, le montrer avec les propriétés recommandées et leur raison ; le créer dans Notion seulement après l'accord explicite de l'auteur. (project)
---

# Rédiger un ticket du Backlog unifié

À utiliser seulement quand quelqu'un demande un ticket, une carte ou une entrée de backlog à partir de ce qu'il colle. Ne le propose jamais de toi-même.

Règle d'or : **tu n'inventes jamais de solution**. Tout ce que le ticket dit vient de l'entrée, de la maquette ou du code lu. Ce que l'entrée laisse ouvert devient une question.

## Déroulé

1. **Modèle** : un lien de page ou un modèle nommé dans la demande vaut choix, sans question ; pour un modèle nommé, prends son identifiant dans la liste de `python -m skills.draft_ticket.scripts.template`, sans la montrer. Sinon, lance ce script, montre la liste et attends la réponse (question en texte). Puis `python -m skills.draft_ticket.scripts.template "<lien ou identifiant>"` : les rubriques de la page. « Page quelconque » : dis à l'auteur que ni son contenu ni ses propriétés ne sont recopiés ; seuls restent ses titres, ses cases décochées et ses vues liées. « Format Autometa (sans modèle) » : forme du § 2.
2. **Maquette** : pour chaque lien Figma, `python -m skills.draft_ticket.scripts.mockup "<lien>"`, puis regarde chaque image citée avec l'outil Read. Suis `skills/draft_ticket/mockup.md`.
3. **Contexte** : `python -m skills.draft_ticket.scripts.context` (statuts proposables, types, squads, labels, modèles, équipes actives, épics actifs, tickets récents).
4. **Code** : si l'entrée décrit un comportement existant d'un produit dont le dépôt est public, ou affirme qu'une fonction y manque, vérifie-le avec le skill `github`. Le constat va dans les sources, avec le chemin du fichier ; jamais en solution, jamais en piste.
5. **Rédaction** : trie l'entrée (§ 1), rédige rubrique par rubrique (§ 2). Exemples : `skills/draft_ticket/examples.md`.
6. **Propriétés** (§ 3, § 4).
7. **Auteur** : `python -m skills.draft_ticket.scripts.author --team "<équipe recommandée>"`. Si ses rôles sont inconnus, demande-lui son rôle (PM, design, dev ou data, autre) et mets le champ correspondant dans le brouillon (`author_field`). Correspondance : PM de l'équipe destinataire → `POM` ; PM d'une autre équipe → `Contributeurs` ; design → `UX` ; dev ou data → `Développeurs` ; tout autre rôle → `Contributeurs`. Sans compte Notion, dis-lui que le ticket sera créé sans auteur inscrit.
8. **Relecture** : lance un sous-agent avec l'outil Agent. Donne-lui la consigne `skills/draft_ticket/review.md`, l'entrée d'origine complète avec les textes relevés dans la maquette et le constat du code, le brouillon (propriétés avec leurs raisons comprises) et les rubriques de la page, ou la forme sans modèle du § 2. Attends son retour, puis corrige chaque écart rendu. Ne montre que le brouillon corrigé, jamais la liste des écarts.
9. **Doublons** : `python -m skills.draft_ticket.scripts.duplicates "<titre>"`. Un candidat déjà livré (statut en prod) qui traite du même sujet : vérifie dans le code ce qu'il a livré (étape 4) avant d'en parler.
10. **Vérification**, seulement après la relecture corrigée : écris le brouillon (§ 6) avec Bash, dans le dossier de la conversation : `mkdir -p "/tmp/$AUTOMETA_CONVERSATION_ID" && cat > "/tmp/$AUTOMETA_CONVERSATION_ID/ticket-draft.json" <<'EOF'` … `EOF`. Lance `python -m skills.draft_ticket.scripts.create` (rien n'est créé). Lis « La page pose » et « Le brouillon remplace » (§ 3).
11. **Proposition** (§ 5). Attends un accord explicite (« go », « crée-le », « ok »). Applique les corrections demandées au brouillon, relance la vérification, et remontre si elles sont importantes.
12. **Création** : `python -m skills.draft_ticket.scripts.create --go`. Donne le lien du ticket. Le brouillon est supprimé après la création, même incomplète : pour un autre ticket, écris-en un nouveau. Une correction après la création se fait dans Notion, par le lien donné : ne relance jamais `--go` pour corriger.

Si un script répond « Refusé » ou « Notion répond … », corrige et relance la vérification. Après « Statut non proposable », « Type inconnu », « Squad inconnue », « Label inconnu » ou « Relation refusée », relis d'abord le contexte dans Notion (`python -m skills.draft_ticket.scripts.context --refresh`) : un nom a pu changer depuis la dernière synchronisation. Sauf « Un ticket au même titre vient d'être créé » : donne ce lien à l'auteur et ne relance pas, même sous un autre titre. Après « Ticket créé mais incomplet », donne le lien et ce qui manque, à compléter dans Notion : ne relance jamais `--go`. Après « Notion ne répond pas » pendant `--go`, vérifie si le ticket existe (`python -m skills.draft_ticket.scripts.duplicates "<titre>"`, ou dans Notion) avant de relancer.

## 1. Trier l'entrée

« Attendu » désigne ci-dessous la rubrique de solution : « Attendu » sans modèle, sinon la rubrique de la page qui dit ce qu'il faut faire.

| Ce que c'est | Où ça va |
|---|---|
| Besoin, problème, origine (support, réglementation, partenaire, données) | paragraphe d'ouverture |
| Règle, comportement, cas limite, texte exact, donnée affichée | « Attendu » ; textes recopiés mot pour mot, avec le vocabulaire de l'auteur |
| Décision de l'auteur ou du PM, même quand elle nomme un outil ou un composant | « Attendu », comme une contrainte |
| Livrable technique demandé sur le ton de l'exigence (« stocker l'opt-out par utilisateur », « une table dédiée ») | « Attendu » : c'est ce que le ticket livre |
| Contrainte externe : format imposé par un partenaire, paramètre d'URL fixé par un autre produit, délai légal | « Attendu », comme une contrainte |
| Discussion d'implémentation : idée d'un dev, diagnostic de l'auteur sur le code, idée sur le ton du « on pourrait », option renvoyée à plus tard | « Pistes techniques évoquées », attribuée par rôle, telle qu'elle a été dite, sans la durcir ni la compléter |
| Option discutée puis écartée | « Pistes techniques évoquées », avec « (écartée : motif) » si le motif est donné |
| Solution proposée par un usager ou le terrain | elle exprime le besoin : cite-la comme proposition du terrain, sans la présenter comme décidée |
| Réponse floue (« a priori », « genre ça ») | pas une décision : « À trancher » ou « (à confirmer) » |
| Hypothèse à vérifier | ouverture ou « Attendu » : « hypothèse : … » |
| Suite prévue dans un autre ticket | « Attendu » : « Hors périmètre (prévu ensuite) : … » |
| Dépendance bloquante | première puce d'« Attendu » : « Prérequis : … » |
| Valeur en fourchette (« 1 mois mini, 2 ce serait le luxe ») | « À trancher », avec la fourchette |
| Question réglée plus loin dans l'entrée | la réponse, dans « Attendu » |
| Aparté, impression isolée, anecdote, autre sujet | nulle part |

Ne calcule aucun chiffre que l'entrée ne donne pas. Vérifie que chaque question posée dans l'entrée a reçu une réponse explicite ; sinon, « À trancher ». Recopie les URL en entier. Reconstitue les noms déformés par la dictée quand c'est évident (`updated at` → `updated_at`), sinon signale le doute.

## 2. Forme du ticket

### Au modèle

- Chaque élément trié va dans la rubrique de la page qui l'attend, d'après son titre et son texte d'aide. La rubrique de solution suit les règles d'« Attendu » ci-dessous.
- Rubrique sans matière dans l'entrée : absente du brouillon. Rubrique marquée « (suivi : ne pas remplir) » : jamais remplie. Case à cocher : jamais cochée.
- Dans une rubrique, pas de titre : du gras ou des puces.
- Questions ouvertes, pistes techniques, sources sans rubrique dans la page : en fin de ticket, sous `## À trancher`, `## Pistes techniques évoquées`, `## Sources`, seulement si elles ont du contenu.
- Le marqueur `:autometa:` ouvre la première rubrique remplie : inutile de l'écrire.

### Sans modèle

```
# <Titre>

:autometa: <Paragraphe d'ouverture>

## Périmètre
- Utilisateurs : …
- Écrans / parcours : …

## Attendu
- …
- Maquette : <lien Figma>

## À trancher
- … (qui tranche)

## Pistes techniques évoquées
- …

## Sources
- …
```

### Règles communes

- **Titre** : un verbe à l'infinitif et son objet ; court, actif, explicite, 80 caractères au plus ; des mots que comprend quelqu'un qui n'a pas suivi la conversation. Un emoji est permis. Pas de « ETQ », pas de « URGENT ».
- **Ouverture** (sans modèle) : directement sous le titre, sans en-tête, commence par `:autometa:` (le responsable le retire après relecture). 2 ou 3 phrases, 60 mots au plus : qui est concerné, quel problème, d'où il vient, ce qu'on veut obtenir.
- **Attendu** : des puces courtes, une idée par puce. Plusieurs blocs (variantes A et B, vue pro et vue candidat) : un intitulé en gras (`**Version A**`) puis ses puces, sans puces imbriquées. Si la solution reste à concevoir : « Solution à concevoir par l'UX », puis ce qui doit être vrai à la fin. Un critère de recette déduit par toi est marqué « (proposé) ».
- **À trancher** : les inconnues qui changent le travail, formulées pour qu'on y réponde, avec qui tranche. Zéro question est une bonne réponse.
- **Pistes techniques évoquées** et **Sources** : seulement si l'entrée ou le code lu en contient.
- **Longueur** : la prose de tout le ticket (ouverture, rubriques, puces d'« Attendu ») tient en 150 mots ; un changement de texte, en 60. Les textes recopiés, les livrables, les critères de recette, les pistes et les sources ne comptent pas. Ne coupe jamais un texte exact ni un livrable.
- **Données personnelles** : aucun nom de personne, de structure partenaire, d'e-mail ; les membres de l'équipe sont désignés par leur rôle. Rappelle-toi que les conversations d'autometa sont lisibles par tous.

## 3. Propriétés

Pour chacune, la meilleure valeur parmi celles du contexte, suivie d'une raison de dix mots au plus :

- **Équipe** : celle dont le produit et l'écran sont concernés. L'équipe de l'auteur est un indice. Quand un membre d'une équipe demande quelque chose sur le produit d'une autre équipe : propose les deux et demande laquelle (ou les deux). Un demandeur du support, du déploiement, de la sécurité ou de la direction n'est pas une équipe destinataire.
- **Épic** : l'épic actif de l'équipe qui correspond clairement ; sinon, aucun.
- **Statut** (§ 4), **Type**.
- **Squad(s) bizdev**, **Label**, **Documentation à maj** : seulement si l'entrée le justifie ; sinon, rien.
- **Champ de l'auteur** (étape 7).

Modèle du Backlog : les valeurs qu'il pose (« La page pose ») restent, sauf celles que le brouillon remplace ; pour retirer un squad ou un label qu'il pose, `[]`. Page quelconque : aucune ne reste, chacune est vidée à la création (« (vidé) » dans « Le brouillon remplace »). Tu ne proposes jamais `Priorité`, `Période`, `Estimation`, un champ calculé ni une personne autre que l'auteur. Si un modèle du Backlog pose un POM qui n'est pas l'auteur, signale-le : il restera sur le ticket, sauf si l'auteur s'inscrit en `POM` avec un compte Notion (sans compte, le POM du modèle reste).

**Doublons** : parmi les candidats du script, ne retiens que ceux qui traitent vraiment du même sujet (deux au plus) ; propose alors de compléter le ticket existant plutôt que d'en créer un. Aucun candidat convaincant : n'en parle pas.

## 4. Statut recommandé

Lis ce qui existe, pas l'urgence. Prends la première ligne vraie ; les noms exacts sont les statuts proposables du contexte :

| # | L'entrée montre… | Statut |
|---|---|---|
| 1 | un sujet volontairement mis de côté | `stand-by` |
| 2 | une idée sans engagement, ni règle ni comportement attendu (« pas urgent » seul ne suffit pas) | `Bac à sable 🏝️` |
| 3 | la règle centrale est inconnue (métier, réglementaire, partenaire), ou une analyse doit précéder la conception | `Métier` |
| 4 | le besoin est voulu, mais plusieurs options restent ouvertes ou le périmètre est à découper | `Cadrage` |
| 5 | il faut concevoir un écran et aucune maquette n'existe | `𝗨𝗫 À faire` |
| 6 | une maquette est en cours, ou ne couvre qu'une partie | `𝗨𝗫/𝗗𝗘𝗩 Conception` |
| 7 | une maquette du changement existe et rien ne dit qu'elle est validée | `𝗨𝗫 À valider` |
| 8 | tout est donné : règle, textes, maquette validée ou inutile | `𝗗𝗘𝗩 Prêt à développer` |

Un point périphérique ouvert (un seuil, un libellé, un cas rare) ne fait pas changer de ligne. Un lien Figma qui n'est pas une maquette du changement (documentation, vue d'ensemble) ne compte pas. Si tu ignores si la maquette est validée, choisis quand même et demande confirmation. Tu peux recommander `𝗗𝗘𝗩 Prêt à développer` ; l'auteur choisit.

## 5. Proposition dans le chat

```
<le ticket en Markdown, rubrique par rubrique sous les titres de la page>

---
**Équipe** : <équipe> (<raison>) · **Épic** : <épic ou aucun> (<raison>) · **Statut** : <statut> (<raison>) · **Type** : <type> (<raison>) · <Squad(s) bizdev, Label, Documentation à maj s'il y a lieu, avec leur raison> · **Vous** : dans <champ> (<raison>)
<modèle du Backlog : La page pose aussi : <valeurs de « La page pose » que le brouillon ne remplace pas>>
<au plus 3 questions : équipe entre deux, maquette validée ?, ticket proche à compléter, lien annoncé mais absent, POM posé par le modèle>
Je crée le ticket ? Vous pouvez changer les propriétés ou le texte.
```

Pose les questions en texte (pas d'outil de question), 3 au plus en tout, statut compris : garde les plus utiles. Ne répète pas une question d'« À trancher », ni une réponse que l'entrée donne déjà.

## 6. Brouillon pour la création

`/tmp/$AUTOMETA_CONVERSATION_ID/ticket-draft.json` (écrit avec Bash) :

```json
{
  "title": "<titre, sans #>",
  "template": "<lien ou identifiant de la page choisie ; absent sans modèle>",
  "sections": {"<titre exact d'une rubrique de la page>": "<son contenu en Markdown>"},
  "tail": "<## À trancher, ## Pistes techniques évoquées, ## Sources et leur contenu ; absent si vide>",
  "body": "<sans modèle seulement : le ticket sans la ligne de titre, en commençant par :autometa:>",
  "teams": ["<nom exact d'équipe du contexte>"],
  "status": "<statut proposable exact, du contexte>",
  "types": ["<type exact, du contexte>"],
  "epic": "<nom exact d'un épic actif de ces équipes, ou absent>",
  "squads": ["<squad exacte du contexte>"],
  "labels": ["<label exact du contexte>"],
  "doc_update": true,
  "figma": "<lien Figma ou absent>",
  "author_field": "<POM|UX|Développeurs|Contributeurs, seulement si l'auteur a donné son rôle>"
}
```

Avec `template` : `sections` et `tail`, jamais `body`. Sans `template` : `body`, ni `sections` ni `tail`. `squads`, `labels` et `doc_update` sont absents quand tu ne les proposes pas ; `"squads": []` ou `"labels": []` vide ceux que pose le modèle.

Le script refuse, avant toute écriture : une rubrique inconnue, ambiguë, en double, de suivi ou vide ; un titre dans une rubrique ; une fin de ticket sous un autre titre que les trois admis ; un corps de 100 blocs ou plus, un paragraphe ou une cellule de tableau de 2 000 caractères ou plus (découpe les longs textes recopiés en paragraphes) ; un lien qui n'est pas en `http://` ou `https://`, un lien Figma illisible ; une équipe, un épic, une squad ou un label qui ne correspond pas à Notion ; `teams`, `types`, `squads` ou `labels` qui n'est pas une liste de textes, `doc_update` qui n'est pas `true` ou `false`. Corrige et relance la vérification.

## Liste de vérification finale

- [ ] Titre : un verbe à l'infinitif et son objet, sans jargon opaque.
- [ ] Sans modèle, ouverture directement sous le titre, commençant par `:autometa:` ; au modèle, le marqueur est ajouté à la création.
- [ ] Aucune solution de toi ; chaque discussion d'implémentation de l'entrée est dans « Pistes techniques évoquées », attribuée.
- [ ] Chaque texte exact, livrable, lien et question restée ouverte de l'entrée est dans le ticket.
- [ ] Rubriques de suivi vides, aucune case cochée, aucune rubrique remplie sans matière.
- [ ] Aucun nom de personne, de structure, ni donnée d'exemple de maquette.
- [ ] Chaque propriété a sa raison ; 3 questions au plus ; relecture faite et écarts corrigés.
