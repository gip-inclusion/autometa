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
46 passed, 229 deselected, 1 warning in 0.67s
```

**Contenu prouvé**

| Chemin | Empreinte d'arbre |
|---|---|
| `web` | `076291216b63bcee361aa8e0eb643accac77ccf2` |
| `lib` | `ba24939df1a09681bc45aa9e5a487befe79c9f27` |
| `scripts` | `fa0a649db093cf24993951470103f100e52a8684` |
| `skills` | `eb01d9579a6d4f2e68993320adcbb80160696ac4` |
| `alembic` | `2978b92df570ee2ed2bec5b46f170fb9a4d0c51c` |
| `tests` | `e2fd4ed27cd676e70c1b55a011e9c2c5bcd8737c` |
| `browser` | `6d34119eb8d14bc8c099d5ea2f0e90bdd7e619dc` |

**Verdict** — démontré.
