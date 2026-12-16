# DOD-3

**Critère** — Les rubriques nourries par mes notes sont remplies, les rubriques de suivi restent vides, aucune case n'est cochée, et ce qui n'a pas de rubrique (questions ouvertes, pistes techniques, sources) est ajouté en fin de ticket.
**Commande** — `uv run --frozen pytest tests/test_backlog.py tests/test_backlog_creation.py tests/test_backlog_templates.py tests/test_draft_ticket_scripts.py -k dod_3_ -q`
**Code de sortie** — 0
**Sortie** — 

```
..............................................                           [100%]
=============================== warnings summary ===============================
tests/conftest.py:40
  /Users/cdarnis/orca/workspaces/autometa/cdarnispro-feat-tickets-pm/tests/conftest.py:40: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
46 passed, 231 deselected, 1 warning in 0.66s
```

**Contenu prouvé**

| Chemin | Empreinte d'arbre |
|---|---|
| `web` | `076291216b63bcee361aa8e0eb643accac77ccf2` |
| `lib` | `93121e43c8d4852549f7440d3be07c8df3511318` |
| `scripts` | `fa0a649db093cf24993951470103f100e52a8684` |
| `skills` | `8f72199e02b155c6dedc2101efabccd011e7a819` |
| `alembic` | `2978b92df570ee2ed2bec5b46f170fb9a4d0c51c` |
| `tests` | `3fc4d5a889373c809f1730d792394779bd9b33f3` |
| `browser` | `6d34119eb8d14bc8c099d5ea2f0e90bdd7e619dc` |

**Verdict** — démontré.
