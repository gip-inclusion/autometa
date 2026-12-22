# DOD-1

**Critère** — Sans page désignée, je vois la liste des modèles du Backlog, « coller le lien d'une page » et « format Autometa (sans modèle) » ; avec un lien, je vois les rubriques de la page, celles de suivi (Recette, Réunions, Démo) marquées comme laissées vides.
**Commande** — `uv run --frozen pytest tests/test_backlog.py tests/test_backlog_creation.py tests/test_backlog_templates.py tests/test_draft_ticket_scripts.py -k dod_1_ -q`
**Code de sortie** — 0
**Sortie** — 

```
.............................                                            [100%]
=============================== warnings summary ===============================
tests/conftest.py:40
  /Users/cdarnis/orca/workspaces/autometa/cdarnispro-feat-tickets-pm/tests/conftest.py:40: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
29 passed, 248 deselected, 1 warning in 1.75s
```

**Contenu prouvé**

| Chemin | Empreinte d'arbre |
|---|---|
| `web` | `b8b3f8924d5e6f30b96725814f624eaaea6b7aaa` |
| `lib` | `3360f290a2e92149224407d61ac79a028f268a1a` |
| `scripts` | `fa0a649db093cf24993951470103f100e52a8684` |
| `skills` | `03aa001f800dc72ddca44d4b92168efc29852508` |
| `alembic` | `bbab8a8bcbf8c975db310845d58feb451f982ebb` |
| `tests` | `04c4a882eaf4a407fa956b1970732d9943082aab` |
| `browser` | `6d34119eb8d14bc8c099d5ea2f0e90bdd7e619dc` |

**Verdict** — démontré.
