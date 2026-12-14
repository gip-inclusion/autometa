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
collected 98 items / 95 deselected / 3 selected

tests\test_attio.py ...                                                  [100%]

====================== 3 passed, 95 deselected in 2.94s =======================
```

**Contenu prouvé**

| Chemin | Empreinte d'arbre |
|---|---|
| `web` | `bb481c6d1fe940469cf3e03cd216971c92d661b9` |
| `lib` | `c110f880e91e35bf1598ffba16908767c81c0f0f` |
| `scripts` | `259afd99e4b7b14939bca40632a369ba8e6ab55d` |
| `skills` | `cf7012a9669a53d5ac4e02cf7906e0b17e1a4fea` |
| `alembic` | `4f8df4ea3d30c9cf88de80239bbf1223756a247a` |
| `tests` | `8b70492bd21c7ff539b044ab29b06d9ef14f5c1a` |
| `browser` | `6c0f7f6ea7fc16407a2fdc7cd11c7218c7b35ea5` |

**Verdict** — démontré.
