# DOD-3

**Critère** — Un tableau de bord lit les entrées d'un pipe Attio, depuis son cron ou en direct depuis sa page.
**Commande** — `uv run --frozen pytest tests/test_attio.py -k dod_3`
**Code de sortie** — 0
**Sortie** — 

```
============================= test session starts =============================
platform win32 -- Python 3.14.3, pytest-9.0.3, pluggy-1.6.0
rootdir: C:\Users\MeHd1\factory\plateforme-inclusion\data\autometa-pr\wt-attio
configfile: pytest.ini
plugins: anyio-4.14.2, base-url-2.1.0, cov-7.1.0, mock-3.15.1, playwright-0.9.0, xdist-3.8.0
collected 90 items / 85 deselected / 5 selected

tests\test_attio.py .....                                                [100%]

====================== 5 passed, 85 deselected in 19.56s ======================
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
