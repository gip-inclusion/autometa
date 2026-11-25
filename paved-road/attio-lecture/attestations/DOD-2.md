# DOD-2

**Critère** — Quand je demande à l'agent de retrouver des structures selon un critère (type, département, source), il rend la liste lue dans Attio, 500 enregistrements au plus. Les contacts se comptent sans liste nominative (DOD-4).
**Commande** — `uv run --frozen pytest tests/test_attio.py -k dod_2`
**Code de sortie** — 0
**Sortie** — 

```
============================= test session starts =============================
platform win32 -- Python 3.14.3, pytest-9.0.3, pluggy-1.6.0
rootdir: C:\Users\MeHd1\factory\plateforme-inclusion\data\autometa-pr\wt-attio
configfile: pytest.ini
plugins: anyio-4.14.2, base-url-2.1.0, cov-7.1.0, mock-3.15.1, playwright-0.9.0, xdist-3.8.0
collected 90 items / 87 deselected / 3 selected

tests\test_attio.py ...                                                  [100%]

====================== 3 passed, 87 deselected in 24.64s ======================
```

**Contenu prouvé**

| Chemin | Empreinte d'arbre |
|---|---|
| `web` | `bb481c6d1fe940469cf3e03cd216971c92d661b9` |
| `lib` | `87cdfea00f2b18b9df7781469a7b25408eab5ade` |
| `scripts` | `259afd99e4b7b14939bca40632a369ba8e6ab55d` |
| `skills` | `b247bee96d45adb25d927b9048cb685406c3437e` |
| `alembic` | `4f8df4ea3d30c9cf88de80239bbf1223756a247a` |
| `tests` | `7c5b73a8531c1f09235378398ace1285f78349ae` |
| `browser` | `6c0f7f6ea7fc16407a2fdc7cd11c7218c7b35ea5` |

**Verdict** — démontré.
