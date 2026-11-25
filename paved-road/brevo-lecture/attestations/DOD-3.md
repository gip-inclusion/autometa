# DOD-3

**Critère** — Un tableau de bord compte les envois par modèle sur les 30 derniers jours, et sur 90 jours au plus. Pour un compte qui envoie 30 000 emails par mois, la réponse arrive en moins de 10 secondes.
**Commande** — `uv run --frozen pytest tests/test_brevo.py -k dod_3`
**Code de sortie** — 0
**Sortie** — 

```
============================= test session starts =============================
platform win32 -- Python 3.14.3, pytest-9.0.3, pluggy-1.6.0
rootdir: C:\Users\MeHd1\factory\plateforme-inclusion\data\autometa-pr\wt-brevo
configfile: pytest.ini
plugins: anyio-4.14.2, base-url-2.1.0, cov-7.1.0, mock-3.15.1, playwright-0.9.0, xdist-3.8.0
collected 51 items / 47 deselected / 4 selected

tests\test_brevo.py ....                                                 [100%]

============================== warnings summary ===============================
.venv\Lib\site-packages\fastapi\testclient.py:1
  C:\Users\MeHd1\factory\plateforme-inclusion\data\autometa-pr\wt-brevo\.venv\Lib\site-packages\fastapi\testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient as TestClient  # noqa

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
================= 4 passed, 47 deselected, 1 warning in 3.21s =================
```

**Contenu prouvé**

| Chemin | Empreinte d'arbre |
|---|---|
| `web` | `408d71f37d12b905827ca8145f42c692f8d7da31` |
| `lib` | `e34ccce461372c0326b79fe9ee56212d2207a459` |
| `scripts` | `259afd99e4b7b14939bca40632a369ba8e6ab55d` |
| `skills` | `4be03b4085bfbd28a34cd5b69a2e30e2d02f032e` |
| `alembic` | `4f8df4ea3d30c9cf88de80239bbf1223756a247a` |
| `tests` | `9e7968928866dfa1082ea548f9fc27a9e25d4ccb` |
| `browser` | `6c0f7f6ea7fc16407a2fdc7cd11c7218c7b35ea5` |

**Verdict** — démontré.
