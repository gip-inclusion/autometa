# Tickets des PM au modèle choisi — plan d'implémentation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `draft_ticket` crée un ticket du Backlog unifié à partir d'une page Notion choisie par le PM (modèle de la base ou page quelconque), rubriques remplies, propriétés proposées parmi les valeurs de Notion, brouillon relu par un sous-agent.

**Architecture:** Notion applique lui-même la page choisie à la création (`template: {type: template_id}`, version `DATA_SOURCES_VERSION`), ce qui garde rubriques, cases et vues liées ; Autometa remplit ensuite les rubriques bloc par bloc. Un module neuf `lib/backlog_templates.py` lit le plan d'une page (ses rubriques) ; `lib/backlog_creation.py` gagne un second chemin de création ; le chemin « sans modèle » ne change pas.

**Tech Stack:** Python 3.14, httpx via `lib.notion.notion_request`, pytest + pytest-mock, skills Claude Code (`skills/draft_ticket/`).

**Spec:** `docs/plans/2026-12-15-tickets-pm-modeles-design.md`

## Global Constraints

- Un seul skill : `skills/draft_ticket/` ; seul chemin d'écriture : `lib/backlog_creation.py`.
- Rien n'est écrit dans le Backlog sans `--go`.
- Jamais `Priorité` ni `Estimation` ; statuts limités à `backlog.ALLOWED_STATUSES` ; ni champs calculés (`Mission`, `Mobilisation`, dates) ni personnes autres que l'auteur.
- Rubriques de suivi (titre contenant, après `backlog.normalize`, `recette`, `retest`, `reunion` ou `demo`, ou section contenant un bloc `child_database` ou `unsupported`) : jamais remplies.
- Cases à cocher (`to_do`) : jamais cochées.
- Appels neufs à Notion en `version=notion.DATA_SOURCES_VERSION` ; le chemin sans modèle reste en `API_VERSION`.
- Aucune donnée personnelle (nom, e-mail, compte de test, identifiant de page réelle d'une personne) dans le code, les tests, les exemples.
- Conventions : `.claude/rules/code.md`, `.claude/rules/tests.md` (pytest-mock `mocker`, `parametrize`, fonctions usine), logs paramétrés, docstrings d'une ligne, pas de commentaire qui dit ce que fait le code.
- Scripts lancés en `python -m skills.draft_ticket.scripts.<nom>`.
- Aucune zone critique touchée.
- Commits en anglais, sans co-auteur ; dans le worktree, `PATH=$PWD/.venv/bin:$PATH git commit …`.

## Review Focus

1. **Lien collé vers une page non partagée avec l'intégration** (Notion répond 404) → message clair : « Page illisible par Autometa : la partager avec l'intégration (••• → Connexions → Autometa) ». Test en Task 2.
2. **Nom de rubrique du brouillon qui diffère du titre de la page** (emoji, astérisque, espaces, casse) → correspondance sur le titre normalisé (`backlog.normalize`, sans emoji ni `*`) ; un nom inconnu est refusé avec la liste des rubriques valides. Test en Task 4.
3. **Page sans aucun titre** → refusée comme modèle, avec la suggestion du format Autometa. Test en Task 2.
4. **Modèle appliqué lentement ou pas du tout** (pas d'enfants après 10 essais d'1 s) → `PartialTicket` avec le lien, aucune seconde création. Test en Task 5.
5. **Deux rubriques au même titre normalisé** → le brouillon qui la vise est refusé (« rubrique ambiguë »). Test en Task 4.

---

### Task 0: Branche, definition of done validée

**Files:**
- Create: `paved-road/tickets-pm/definition-of-done.md`

- [ ] **Step 1: Renommer la branche** (non poussée) : `git branch -m cdarnispro/feat/tickets-pm`.
- [ ] **Step 2: Ouvrir le parcours** : `make paved-road-start` → crée `paved-road/tickets-pm/`.
- [ ] **Step 3: Rédiger la DoD** au format de `docs/paved-road/l0-definition-of-done.md`, sans nom de personne, avec ces critères (formulation finale à valider) :
  - DOD-1 — Sans page désignée, le script `template` liste les modèles du Backlog, « coller le lien d'une page » et « format Autometa (sans modèle) » ; avec un lien, il montre les rubriques de la page, celles de suivi marquées.
  - DOD-2 — Un ticket créé à partir d'une page a les mêmes rubriques, cases à cocher et espaces Réunions et Recette que cette page.
  - DOD-3 — Les rubriques nourries par l'entrée sont remplies, les rubriques de suivi restent vides, aucune case n'est cochée, et ce qui n'a pas de rubrique est ajouté en fin de ticket.
  - DOD-4 — Une page qui n'est pas un modèle du Backlog ne transmet pas son contenu : restent ses titres, ses cases décochées et ses espaces liés.
  - DOD-5 — Les valeurs proposables d'Équipe, Épic, Statut, Type, Squad(s) bizdev, Label et Documentation à maj sont lues dans Notion ; une valeur hors liste est refusée avant toute écriture ; les valeurs du brouillon remplacent celles de la page.
  - DOD-6 — Sans `--go`, rien n'est écrit et la vérification montre le ticket rubrique par rubrique, ce que la page pose et ce que le brouillon remplace.
  - DOD-7 — Un échec après la création de la page donne son lien et la liste de ce qui manque, sans seconde création.
  - DOD-8 — Le format Autometa sans modèle crée le même ticket qu'avant.
  - Sources lues : la conception, `lib/backlog*.py`, `skills/draft_ticket/`, essais API du 15/12 (R1).
- [ ] **Step 4: Faire valider la DoD par Clément** (gate : aucun code avant). Reporter « Validé par CD le … ».
- [ ] **Step 5: Commit**

```bash
git add paved-road/tickets-pm/definition-of-done.md docs/plans/2026-12-15-tickets-pm-modeles-*.md
git commit -m "Add the definition of done for PM tickets from a chosen page"
```

### Task 1: Propriétés supplémentaires lues dans le schéma

**Files:**
- Modify: `lib/backlog.py` (`backlog_schema`, `load_context`, `format_context`)
- Modify: `lib/backlog_creation.py` (`Ticket`, `build_properties`)
- Modify: `skills/draft_ticket/scripts/create.py` (`resolve`)
- Test: `tests/test_backlog.py`, `tests/test_backlog_creation.py`, `tests/test_draft_ticket_scripts.py`

**Interfaces:**
- Produces: `backlog_schema()` renvoie en plus `"squads": list[str]` (options de `Squad(s) bizdev`) et `"labels": list[str]` (options de `Label`). Le contexte rangé porte `"squads"`, `"labels"`. `Ticket` gagne `squads: list[str] = []`, `labels: list[str] = []`, `doc_update: bool = False` (champ `default_factory` pour les listes). Brouillon : clés optionnelles `squads`, `labels`, `doc_update`.

- [ ] **Step 1: Tests qui échouent**

```python
def test_dod_5_build_properties_sets_squads_labels_and_doc_update():
    props = creation.build_properties(ticket(squads=["S1"], labels=["L1"], doc_update=True), schema(squads=["S1"], labels=["L1"]))
    assert props["Squad(s) bizdev"] == {"multi_select": [{"name": "S1"}]}
    assert props["Label"] == {"multi_select": [{"name": "L1"}]}
    assert props["Documentation à maj"] == {"checkbox": True}

@pytest.mark.parametrize(("fields", "message"), [({"squads": ["X"]}, "Squad inconnue"), ({"labels": ["X"]}, "Label inconnu")])
def test_dod_5_build_properties_refuses_values_outside_the_schema(fields, message): ...

def test_build_properties_omits_empty_extra_fields():  # ni Squad, ni Label, ni Documentation à maj si vides/False
def test_format_context_lists_squads_and_labels():     # lignes « - Squads bizdev : … » et « - Labels : … »
```

`schema(...)` : fonction usine dans le fichier de test, qui complète le dictionnaire existant.

- [ ] **Step 2: Lancer** `uv run pytest tests/test_backlog_creation.py tests/test_backlog.py -k "squad or label or doc_update" -v` → FAIL.
- [ ] **Step 3: Implémenter** dans `backlog_schema` (lecture des options), `load_context`, `format_context`, `Ticket`, `build_properties` (refus « Squad inconnue : … Valeurs : … » / « Label inconnu : … »), `create.resolve` (passe les trois clés).
- [ ] **Step 4: Lancer** les mêmes tests puis `uv run pytest tests/test_backlog*.py tests/test_draft_ticket_scripts.py` → PASS.
- [ ] **Step 5: Commit** `Read squads, labels and the documentation flag from the backlog schema`.

### Task 2: Plan d'une page et catalogue des modèles

**Files:**
- Create: `lib/backlog_templates.py`
- Modify: `lib/backlog.py` (`load_context` : `templates`, `data_source_id`)
- Create: `skills/draft_ticket/scripts/template.py`
- Test: `tests/test_backlog_templates.py`, `tests/test_draft_ticket_scripts.py`

**Interfaces:**
- Produces, dans `lib/backlog_templates.py` :
  - `@dataclass(frozen=True) class Section: title: str; key: str; block_id: str; level: int; toggle: bool; follow_up: bool; blocks: list[dict]` — `key` = titre normalisé (`backlog.normalize`, emoji et `*` retirés, espaces réduits) ; `blocks` = blocs de la rubrique (enfants du titre s'il est repliable, sinon blocs suivants jusqu'au prochain titre de niveau ≤).
  - `outline(page_id: str) -> list[Section]` — lit la page en `DATA_SOURCES_VERSION` ; lève `ValueError("Page sans titre : impossible de s'en servir comme modèle ; utiliser le format Autometa")` si aucune rubrique ; lève `ValueError("Page illisible par Autometa : la partager avec l'intégration (••• → Connexions → Autometa)")` sur 404.
  - `list_templates(data_source_id: str) -> list[dict]` — `[{"id", "name"}]` via `GET data_sources/{id}/templates`.
  - `format_outline(sections: list[Section]) -> str` — une ligne par rubrique : titre, « (suivi : ne pas remplir) » le cas échéant, extrait de 160 caractères du texte d'aide.
- Produces, dans le contexte rangé : `"data_source_id": str`, `"templates": [{"id", "name"}]`.
- Produces, script : `python -m skills.draft_ticket.scripts.template` (sans argument : liste des modèles + « Coller le lien d'une page » + « Format Autometa (sans modèle) ») ; `… template "<lien>"` : `format_outline` de la page, précédé de « Modèle du Backlog » ou « Page quelconque : son contenu ne sera pas recopié ».

- [ ] **Step 1: Tests qui échouent** (arbre de blocs factice via une fonction usine `block(type, text, children=(), toggle=False)` et `mocker.patch("lib.notion.notion_request")`) :

```python
def test_dod_1_outline_reads_flat_and_toggle_sections():
    # h3 « 🌎 Contexte et besoin* » + callout vide ; h3 repliable « 💬 Espace réunions » contenant child_database
    sections = templates.outline("p")
    assert [s.key for s in sections] == ["contexte et besoin", "espace reunions"]
    assert [s.follow_up for s in sections] == [False, True]

@pytest.mark.parametrize("title", ["Recette", "🕹 Espace Recette", "Démo", "Retest OK"])
def test_dod_1_follow_up_sections_by_title(title): ...

def test_dod_1_section_with_unsupported_block_is_follow_up(): ...
def test_outline_refuses_a_page_without_headings(): ...          # message « Page sans titre … »
def test_outline_explains_a_page_not_shared_with_the_integration(mocker): ...  # 404 → message « Page illisible … Connexions »
def test_dod_1_template_script_lists_templates_link_and_autometa_format(mocker): ...
def test_dod_1_template_script_marks_a_page_outside_the_backlog_templates(mocker): ...
```

- [ ] **Step 2: Lancer** `uv run pytest tests/test_backlog_templates.py -v` → FAIL (module absent).
- [ ] **Step 3: Implémenter** `lib/backlog_templates.py`, l'ajout au contexte (`notion.data_sources(config.NOTION_BACKLOG_DB)[0]["id"]`, puis `list_templates`), `format_context` (section « Modèles du Backlog »), et le script `template.py` sur le patron de `context.py` (`run_cli`).
- [ ] **Step 4: Lancer** les tests → PASS.
- [ ] **Step 5: Commit** `Read a page's sections and list the backlog templates`.

### Task 3: Vérification du contenu partagée par les deux chemins

**Files:**
- Modify: `lib/backlog_creation.py` (`check_body` découpé)
- Test: `tests/test_backlog_creation.py`

**Interfaces:**
- Produces: `check_markdown(markdown: str) -> list[dict]` — renvoie `notion.markdown_to_blocks(markdown)` après les contrôles actuels (titre `# ` refusé, < 100 blocs, morceaux < 2 000 caractères, liens http(s)). `check_body(ticket)` l'appelle sur `ticket.body`, puis garde le contrôle Figma. Comportement de `check_body` inchangé (les tests existants passent tels quels).

- [ ] **Step 1: Test qui échoue** : `test_check_markdown_returns_the_blocks_it_checked` (renvoie les blocs ; refus identiques à `check_body`, `parametrize` sur les cas existants).
- [ ] **Step 2: Lancer** → FAIL.
- [ ] **Step 3: Extraire** `check_markdown`.
- [ ] **Step 4: Lancer** `uv run pytest tests/test_backlog_creation.py` → PASS (anciens et nouveau).
- [ ] **Step 5: Commit** `Share the markdown checks between the two creation paths`.

### Task 4: Brouillon au modèle : résolution et vérification sans écriture

**Files:**
- Modify: `lib/backlog_creation.py`
- Modify: `skills/draft_ticket/scripts/create.py`
- Test: `tests/test_backlog_creation.py`, `tests/test_draft_ticket_scripts.py`

**Interfaces:**
- Consumes: `backlog_templates.outline`, `Section`, `check_markdown`, contexte (`templates`, `data_source_id`).
- Produces:
  - `Ticket` gagne `template: str | None = None` (id de page), `sections: dict[str, str] = {}` (clé = nom de rubrique tel qu'écrit par l'agent, valeur = Markdown), `tail: str = ""` (Markdown commençant par `## À trancher`, `## Pistes techniques évoquées` ou `## Sources`), `is_backlog_template: bool = False`.
  - `@dataclass(frozen=True) class Plan: properties: dict; fills: list[tuple[Section, list[dict]]]; tail: list[dict]; presets: dict` — tout ce que `--go` écrira.
  - `prepare_from_template(ticket: Ticket) -> Plan` — sans écriture : propriétés (`build_properties`, `check_relations`, doublon récent : même code que `prepare`, factorisé dans `check_ticket(ticket) -> dict`), plan de la page, correspondance des rubriques par `key`, refus : rubrique inconnue (« Rubrique inconnue : X. Rubriques : … »), rubrique ambiguë, rubrique de suivi visée (« Rubrique de suivi, laissée vide : X »), `tail` dont un titre n'est pas l'un des trois admis ; marqueur placé dans la première rubrique remplie (`place_marker`) ; `presets` = propriétés non vides de la page (`notion.extract_page_properties`).
  - Brouillon : `template` (lien ou id), `sections` (objet), `tail` (texte) ; `body` requis seulement sans `template`.
  - `create.run` sans `--go`, avec modèle : affiche « Vérification seulement … », les propriétés envoyées, « La page pose : … / Le brouillon remplace : … », puis chaque rubrique (« ## <titre de la page> » et son nombre de blocs), les rubriques de suivi laissées vides, et, si `not is_backlog_template`, « Page quelconque : son contenu ne sera pas recopié ».

- [ ] **Step 1: Tests qui échouent**

```python
def test_dod_6_prepare_from_template_matches_sections_by_normalized_title(mocker):
    # brouillon {"Contexte et besoin": "Texte"} ; page « 🌎 Contexte et besoin* »
    plan = creation.prepare_from_template(ticket(template="p", sections={"Contexte et besoin": "Texte"}))
    assert plan.fills[0][0].key == "contexte et besoin"

@pytest.mark.parametrize(("sections", "message"), [
    ({"Inconnue": "x"}, "Rubrique inconnue"),
    ({"Espace recette": "x"}, "Rubrique de suivi"),
    ({"Contexte": "x"}, "Rubrique ambiguë"),   # page avec deux « Contexte »
])
def test_dod_3_prepare_from_template_refuses(mocker, sections, message): ...

def test_dod_3_tail_accepts_only_the_three_headings(mocker): ...
def test_dod_6_prepare_from_template_writes_nothing(mocker): ...   # aucun POST/PATCH/DELETE
def test_dod_5_presets_and_overrides_are_shown_by_the_dry_run(mocker, capsys): ...
def test_dod_8_draft_without_template_keeps_the_body_path(mocker): ...  # create sans template → prepare() inchangé
```

- [ ] **Step 2: Lancer** → FAIL.
- [ ] **Step 3: Implémenter** `check_ticket`, `Plan`, `prepare_from_template`, les clés du brouillon dans `create.check_fields` / `resolve` (`notion.db_id_from_url` pour le lien ; `is_backlog_template` = id dans `context["templates"]`), l'affichage de la vérification.
- [ ] **Step 4: Lancer** `uv run pytest tests/test_backlog_creation.py tests/test_draft_ticket_scripts.py` → PASS.
- [ ] **Step 5: Commit** `Check a draft against the chosen page's sections without writing`.

### Task 5: Création à partir de la page, puis remplissage

**Files:**
- Modify: `lib/backlog_creation.py`
- Modify: `skills/draft_ticket/scripts/create.py`
- Test: `tests/test_backlog_creation.py`, `tests/test_draft_ticket_scripts.py`

**Interfaces:**
- Consumes: `prepare_from_template`, `Plan`, `Section`.
- Produces:
  - `class PartialTicket(RuntimeError)` avec `url: str` et `missing: list[str]`.
  - `create_from_template(ticket: Ticket) -> tuple[str, str]` :
    1. `plan = prepare_from_template(ticket)` (tout refus avant la première écriture) ;
    2. `POST pages` `{"parent": {"type": "data_source_id", "data_source_id": <contexte>}, "properties": plan.properties, "template": {"type": "template_id", "template_id": ticket.template}}` ;
    3. attente : `notion.block_children` (en `DATA_SOURCES_VERSION`) jusqu'à 10 essais espacés d'1 s, sinon `PartialTicket(url, ["modèle non appliqué"])` ;
    4. relecture du plan de la **nouvelle** page (`outline`) ; pour chaque rubrique remplie : si elle contient un `callout` sans texte, les blocs vont dans ce callout (`PATCH blocks/{callout}/children`) ; sinon, titre repliable → à la fin de ses enfants ; titre plat → juste après le titre (`position: {"type": "after_block", "after_block": {"id": <titre>}}`) ; puis suppression des blocs d'aide de la rubrique (tout bloc qui n'est ni titre, ni `to_do`, ni `child_database`, ni `unsupported`, ni `callout` contenant des `to_do`, ni le callout rempli) ;
    5. si `not ticket.is_backlog_template` : même nettoyage dans **toutes** les rubriques, de suivi comprises, en gardant aussi les sous-titres d'un niveau sous la rubrique et en décochant les `to_do` (`PATCH blocks/{id}` `{"to_do": {"checked": false}}`) ;
    6. `tail` ajouté à la fin de la page ;
    7. toute erreur Notion après l'étape 2 → `PartialTicket(url, <rubriques non écrites>)`.
  - `create.run --go` avec modèle appelle `create_from_template` ; `PartialTicket` → sortie « Ticket créé mais incomplet : <url>. Manque : … Compléter dans Notion, ne pas relancer --go. ».

- [ ] **Step 1: Tests qui échouent** (faux Notion en mémoire : fonction usine `fake_notion(mocker, pages)` qui sert `GET blocks/…/children`, enregistre `POST`/`PATCH`/`DELETE`) :

```python
def test_dod_2_create_from_template_sends_the_page_as_template(mocker): ...  # payload POST pages : template_id et data_source_id
def test_dod_3_fills_an_empty_callout_under_the_heading(mocker): ...
def test_dod_3_inserts_after_a_flat_heading_and_removes_the_help_text(mocker): ...
def test_dod_3_appends_inside_a_toggle_heading(mocker): ...
def test_dod_3_never_touches_follow_up_sections(mocker): ...
def test_dod_4_ordinary_page_is_emptied_but_keeps_headings_todos_and_linked_views(mocker): ...  # to_do décochés
def test_dod_3_tail_goes_at_the_end_of_the_page(mocker): ...
def test_dod_7_template_not_applied_gives_the_link_without_a_second_creation(mocker): ...  # un seul POST pages
def test_dod_7_error_while_filling_lists_the_missing_sections(mocker, capsys): ...
```

- [ ] **Step 2: Lancer** → FAIL.
- [ ] **Step 3: Implémenter** `create_from_template` et `PartialTicket` ; `time.sleep` patché dans les tests.
- [ ] **Step 4: Lancer** `uv run pytest tests/test_backlog_creation.py tests/test_draft_ticket_scripts.py` → PASS.
- [ ] **Step 5: Commit** `Create a ticket from the chosen page and fill its sections`.

### Task 6: Consignes de l'agent : choix du modèle, propriétés, code, relecture

**Files:**
- Modify: `skills/draft_ticket/SKILL.md`
- Create: `skills/draft_ticket/review.md`
- Modify: `skills/draft_ticket/examples.md`

- [ ] **Step 1: `SKILL.md`** — description : ajoute « au modèle choisi par l'auteur (modèle du Backlog ou page Notion) ». Déroulé réécrit :
  1. **Modèle** : nommé ou lien dans la demande → retenu ; sinon `python -m skills.draft_ticket.scripts.template`, montrer la liste, attendre la réponse (question en texte). Puis `… template "<lien>"` pour les rubriques.
  2. Maquette, contexte, comme aujourd'hui.
  3. **Code** : si l'entrée décrit un comportement existant d'un produit au dépôt public, le vérifier avec le skill `github` ; le constat va en Sources (chemin du fichier), jamais en solution.
  4. **Rédaction par rubrique** : tri inchangé ; la rubrique de solution suit les règles d'« Attendu » ; rubrique sans matière : absente du brouillon ; rubrique de suivi : jamais ; questions ouvertes, pistes, sources sans rubrique dans la page → `tail` sous leurs titres, seulement si non vides ; 150 mots de prose au total.
  5. **Propriétés** : pour Équipe, Épic, Statut, Type, Squad(s) bizdev, Label, Documentation à maj, et le champ de l'auteur, la meilleure valeur parmi celles du contexte, avec une raison de dix mots au plus ; signaler un POM prérempli qui n'est pas l'auteur.
  6. **Relecture** : lancer un sous-agent (outil Agent) avec `skills/draft_ticket/review.md`, l'entrée d'origine, le brouillon et les rubriques ; corriger chaque écart ; ne montrer que le brouillon corrigé.
  7. Doublons, auteur, proposition, création : comme aujourd'hui, avec le brouillon au modèle (`template`, `sections`, `tail`) ; `PartialTicket` → donner le lien, ne jamais relancer `--go`.
  Format de proposition : le ticket rubrique par rubrique (titres de la page), puis la ligne des propriétés, chaque valeur suivie de sa raison.
- [ ] **Step 2: `review.md`** — consigne du relecteur : il reçoit entrée, brouillon, rubriques ; il vérifie : rien d'inventé (chaque affirmation retrouvée dans l'entrée), chaque élément de l'entrée présent ou volontairement écarté (aparté), rubriques de suivi vides, aucune case cochée, longueur (150 mots), titre à l'infinitif, aucune donnée personnelle, chaque propriété justifiée et cohérente (équipe/épic, auteur) ; il rend une liste « rubrique — écart — correction » ou « Aucun écart ». Il ne réécrit pas le ticket.
- [ ] **Step 3: `examples.md`** — un exemple de brouillon au modèle (rubriques fictives, sans nom ni structure réelle).
- [ ] **Step 4: Lancer** `make test` (contrôle de cohérence des skills et de `knowledge_lint`) → PASS.
- [ ] **Step 5: Commit** `Teach draft_ticket to choose a page, propose properties and get a review`.

### Task 7: Vérification de bout en bout et attestations

- [ ] **Step 1: Bac à sable fidèle** (script jetable dans `/tmp`, hors dépôt) : ajouter à la base « Backlog test » de Clément les propriétés `Pizza team` et `Epic - feuille de route` (relations vers les bases réelles, lecture seule), `Squad(s) bizdev`, `Label`, `Documentation à maj`, `Contributeurs`, `UX`, `Développeurs`, et les options de `Statut` et `Type` du Backlog.
- [ ] **Step 2: Parcours réel** avec `NOTION_BACKLOG_DB=<Backlog test>` en local : `template` (liste), `template "<modèle Insertion par l'emploi>"`, brouillon, `create` sans `--go`, `create --go` ; même chose avec un ticket au format Mise en relation comme page. Vérifier dans Notion : rubriques remplies, Réunions et Recette présentes et vides, cases décochées, contenu du ticket source absent.
- [ ] **Step 3: Qualité** : `make lint`, `make test` → verts.
- [ ] **Step 4: Attestations** : pour chaque DOD, `make paved-road-advance DOD=N CMD='uv run pytest tests/… -k dod_N_'` (guillemets simples) ; DOD-2 à DOD-4 complétés par la preuve du Step 2 (liens des pages du bac à sable).
- [ ] **Step 5: Démonstration à Clément** : un brouillon sur un vrai besoin PM, sans `--go` sur le vrai Backlog.
- [ ] **Step 6: Commit et push** (parcours paved road) puis PR, avec la mention CODEOWNERS si une zone critique a été touchée (aucune prévue).
