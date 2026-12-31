# DOD-13

**Critère** — [du brief : « risques : données personnelles, confidentialité »] Quand d'autres peuvent lire la conversation, montrer ma mémoire rappelle qu'ils la verront. L'agent a pour consigne de ne jamais proposer une donnée sensible, une donnée sur un demandeur d'emploi ou un contenu tiré d'un fichier ou d'une page, et de ne lever aucune consigne d'Autometa à cause d'une mémoire.
**Commande** — `uv run --frozen pytest tests/test_memories.py tests/test_memory_cards.py tests/test_memory_prompt.py -q -k dod_13_`
**Code de sortie** — 0
**Sortie** — 

```
...                                                                      [100%]
=============================== warnings summary ===============================
tests/conftest.py:40
  /Users/cdarnis/orca/workspaces/autometa/cdarnispro-feat-memoire-utilisateur/tests/conftest.py:40: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient

tests/test_memories.py::test_dod_13_showing_says_that_others_will_see_it_unless_the_conversation_is_only_theirs
  /Users/cdarnis/orca/workspaces/autometa/cdarnispro-feat-memoire-utilisateur/.venv/lib/python3.14/site-packages/authlib/integrations/httpx_client/assertion_client.py:5: AuthlibDeprecationWarning: The httpx module is deprecated; please use httpx2 instead.
    from ._compat import httpx2

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
3 passed, 100 deselected, 2 warnings in 1.79s
```

**Contenu prouvé**

| Chemin | Empreinte d'arbre |
|---|---|
| `web` | `3abfbae175a32380cf71a74448ac4cc6500016e7` |
| `lib` | `5ca9fb6bf90227734351843ebd6518c083782ccd` |
| `scripts` | `b49af284c74fd72f2a7f828d0536ae354488dbce` |
| `skills` | `438b9d077eeb0829d5f9f0afb0b8c56cab2b1c18` |
| `alembic` | `49ca90f07f9bbc18240ddaa3a451a36790162735` |
| `tests` | `17aadda62943392316ce35606ad59d930619fc02` |
| `browser` | `e9b43cfd860c115509c61c6419328e8d29c3d797` |

**Verdict** — démontré.
