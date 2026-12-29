# DOD-3

**Critère** — [du brief : « injecté dans chaque conversation »] Dans une conversation du site, l'agent reçoit à chaque message la mémoire de la personne qui l'a écrit, avec sa taille et le plafond ; un changement vaut dès le message suivant, dans toutes mes conversations. Dans une conversation à plusieurs, chaque message ne reçoit que la mémoire de son auteur.
**Commande** — `uv run --frozen pytest tests/test_memories.py tests/test_memory_cards.py tests/test_memory_prompt.py -q -k dod_3_`
**Code de sortie** — 0
**Sortie** — 

```
........                                                                 [100%]
=============================== warnings summary ===============================
tests/conftest.py:40
  /Users/cdarnis/orca/workspaces/autometa/cdarnispro-feat-memoire-utilisateur/tests/conftest.py:40: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient

tests/test_memory_prompt.py::test_dod_3_every_message_carries_the_memory_of_its_author_with_its_size[CLIBackend]
  /Users/cdarnis/orca/workspaces/autometa/cdarnispro-feat-memoire-utilisateur/.venv/lib/python3.14/site-packages/authlib/integrations/httpx_client/assertion_client.py:5: AuthlibDeprecationWarning: The httpx module is deprecated; please use httpx2 instead.
    from ._compat import httpx2

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
8 passed, 95 deselected, 2 warnings in 1.99s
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
