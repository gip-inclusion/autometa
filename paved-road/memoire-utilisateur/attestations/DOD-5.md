# DOD-5

**Critère** — [décisions des 22 et 29/12 : « l'agent propose, on garde la carte »] Quand l'agent repère un fait durable sur moi, ou quand j'écris « retiens… » ou « oublie… » sans `/my_memory`, une carte apparaît dans la conversation (ajouter, remplacer ou retirer tel souvenir) avec Garder et Ignorer. Rien n'est enregistré avant que je clique sur Garder. Une réponse porte au plus une carte : une seconde proposition dans le même tour est refusée.
**Commande** — `uv run --frozen pytest tests/test_memories.py tests/test_memory_cards.py tests/test_memory_prompt.py -q -k dod_5_`
**Code de sortie** — 0
**Sortie** — 

```
......                                                                   [100%]
=============================== warnings summary ===============================
tests/conftest.py:40
  /Users/cdarnis/orca/workspaces/autometa/cdarnispro-feat-memoire-utilisateur/tests/conftest.py:40: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient

tests/test_memory_cards.py::test_dod_5_a_proposed_addition_shows_a_card_and_saves_nothing_before_keep
  /Users/cdarnis/orca/workspaces/autometa/cdarnispro-feat-memoire-utilisateur/.venv/lib/python3.14/site-packages/authlib/integrations/httpx_client/assertion_client.py:5: AuthlibDeprecationWarning: The httpx module is deprecated; please use httpx2 instead.
    from ._compat import httpx2

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
6 passed, 97 deselected, 2 warnings in 2.31s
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
