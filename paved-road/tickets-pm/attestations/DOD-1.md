# DOD-1

**Critère** — Sans page désignée, je vois la liste des modèles du Backlog, « coller le lien d'une page » et « format Autometa (sans modèle) » ; avec un lien, je vois les rubriques de la page, celles de suivi (Recette, Réunions, Démo) marquées comme laissées vides.
**Commande** — `uv run --frozen pytest tests/test_backlog.py tests/test_backlog_creation.py tests/test_backlog_templates.py tests/test_draft_ticket_scripts.py -k dod_1_ -q`
**Code de sortie** — 0
**Sortie** — 

```
...........................                                              [100%]
=============================== warnings summary ===============================
tests/conftest.py:40
  /Users/cdarnis/orca/workspaces/autometa/cdarnispro-feat-tickets-pm/tests/conftest.py:40: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
27 passed, 229 deselected, 1 warning in 2.79s
```

**Contenu prouvé**

| Chemin | Empreinte d'arbre |
|---|---|
| `web` | `076291216b63bcee361aa8e0eb643accac77ccf2` |
| `lib` | `ff1e9eef7345af2e708888b9f6517213ef19af4b` |
| `scripts` | `fa0a649db093cf24993951470103f100e52a8684` |
| `skills` | `5b488ca7918879c5c1e7d31bd2d4c9cf98b62a2b` |
| `alembic` | `2978b92df570ee2ed2bec5b46f170fb9a4d0c51c` |
| `tests` | `3949f601784128faf8777172ad85f47f00bc5696` |
| `browser` | `6d34119eb8d14bc8c099d5ea2f0e90bdd7e619dc` |

**Verdict** — démontré.
