# DOD-4

**Critère** — Une page qui n'est pas un modèle du Backlog ne transmet pas son contenu au nouveau ticket : restent ses titres, ses cases décochées et ses espaces liés.
**Commande** — `uv run --frozen pytest tests/test_backlog.py tests/test_backlog_creation.py tests/test_backlog_templates.py tests/test_draft_ticket_scripts.py -k dod_4_ -q`
**Code de sortie** — 0
**Sortie** — 

```
.............................................                            [100%]
=============================== warnings summary ===============================
tests/conftest.py:40
  /Users/cdarnis/orca/workspaces/autometa/cdarnispro-feat-tickets-pm/tests/conftest.py:40: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
45 passed, 233 deselected, 1 warning in 0.62s
```

**Contenu prouvé**

| Chemin | Empreinte d'arbre |
|---|---|
| `web` | `b8b3f8924d5e6f30b96725814f624eaaea6b7aaa` |
| `lib` | `803a2f71985ec5e02f618e2319ca1af60c669e77` |
| `scripts` | `fa0a649db093cf24993951470103f100e52a8684` |
| `skills` | `5376aa2260c9a77b758a629c2389c6a6836aa832` |
| `alembic` | `bbab8a8bcbf8c975db310845d58feb451f982ebb` |
| `tests` | `11cc7d676652756f20f533300355aa73163c5c16` |
| `browser` | `6d34119eb8d14bc8c099d5ea2f0e90bdd7e619dc` |

**Verdict** — démontré.
