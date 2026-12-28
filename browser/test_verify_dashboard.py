"""Vérification visuelle d'un tableau de bord, jouée dans Chromium sur des dossiers servis par le test lui-même."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from playwright.sync_api import Page

from lib.dashboard_quality import judge, observe, serve

pytestmark = pytest.mark.browser

REPO = Path(__file__).resolve().parent.parent

# Why: les bibliothèques de graphiques documentées viennent d'un CDN ; leurs vraies versions sont servies hors réseau.
CDN = {"https://cdn.jsdelivr.net/npm/chart.js": "chart.umd.js", "https://cdn.jsdelivr.net/npm/d3@7": "d3.min.js"}
FIXTURES = Path(__file__).resolve().parent / "fixtures"

INDEX = """<!DOCTYPE html>
<html lang="fr">
<head>
    <meta charset="UTF-8">
    <title>Candidatures</title>
    <link rel="stylesheet" href="style.css">
    <script async src="https://matomo.inclusion.beta.gouv.fr/js/container_TvNd7LvK.js"></script>
</head>
<body>
    <h1>Candidatures par mois</h1>
    <div id="error" hidden class="error"></div>
    <canvas id="evolution" width="600" height="300"></canvas>
    <footer>Données mises à jour le <span id="generated-at">…</span></footer>
    <script src="app.js"></script>
</body>
</html>"""

APP_JS = """async function init() {
    const data = await fetch('data.json').then(r => r.json());
    document.getElementById('generated-at').textContent = data.metadata.generated_at;
    const ctx = document.getElementById('evolution').getContext('2d');
    data.valeurs.forEach((v, i) => { ctx.fillStyle = '#000091'; ctx.fillRect(20 + i * 60, 300 - v, 40, v); });
}
init();"""

DATA = {"metadata": {"generated_at": "2026-09-18"}, "valeurs": [120, 150, 180]}

CHART_INDEX = INDEX.replace('    <canvas id="evolution" width="600" height="300"></canvas>\n', "").replace(
    '<script src="app.js">', "".join(f'<script src="{url}"></script>' for url in CDN) + '<script src="app.js">'
)


@pytest.fixture
def offline_libraries(page: Page) -> Page:
    page.route("https://cdn.jsdelivr.net/npm/**", lambda route: route.fulfill(path=FIXTURES / CDN[route.request.url]))
    return page


def make_dashboard(root: Path, app_js: str = APP_JS, data: dict | None = DATA, index: str = INDEX) -> Path:
    directory = root / "interactive" / "candidatures"
    directory.mkdir(parents=True)
    (directory / "index.html").write_text(index)
    (directory / "style.css").write_text("body { font-family: sans-serif; }")
    (directory / "app.js").write_text(app_js)
    if data is not None:
        (directory / "data.json").write_text(json.dumps(data))
    return directory


def errors_seen(page: Page, directory: Path, expected_charts: int = 0) -> list[str]:
    with serve(directory) as url:
        issues = judge(observe(page, url), expected_charts)
    return [i["message"] for i in issues if i["severity"] == "error"]


def run_skill(directory: Path, *args: str) -> dict:
    run = subprocess.run(
        [sys.executable, "skills/verify_dashboard/scripts/verify_dashboard.py", str(directory), *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    verdict = json.loads(run.stdout)
    assert run.returncode == (0 if verdict["passed"] else 1), run.stderr
    return verdict


def test_dod_1_the_skill_passes_a_healthy_dashboard_without_autometa_running(tmp_path):
    directory = make_dashboard(tmp_path)

    assert run_skill(directory, "--expect-charts", "1") == {"target": str(directory), "passed": True, "issues": []}


def test_dod_1_a_dashboard_built_on_the_official_template_passes(tmp_path):
    directory = tmp_path / "interactive" / "gabarit"
    shutil.copytree(REPO / "docs" / "dashboard-template", directory)
    rows = [{"month": "2026-09", "device": "Ordinateur", "visits": 1204}]
    metadata = {"generated_at": "2026-10-16", "last_month": "2026-09"}
    (directory / "data.json").write_text(json.dumps({"metadata": metadata, "rows": rows}))

    assert run_skill(directory)["passed"] is True


def test_dod_2_a_crashing_script_is_caught_with_its_message(page: Page, tmp_path):
    directory = make_dashboard(tmp_path, app_js=APP_JS.replace("data.valeurs", "data.valeurs_absentes"))

    assert any("forEach" in message for message in errors_seen(page, directory))


# Why: dans le navigateur du skill, pas celui de pytest : la trace que garde la CI ne se termine pas sur une page qui boucle.
def test_a_script_that_never_ends_is_reported_instead_of_blocking(tmp_path):
    directory = make_dashboard(tmp_path, app_js=APP_JS + "setTimeout(() => { while (true) {} }, 50);")

    messages = [issue["message"] for issue in run_skill(directory)["issues"]]
    assert "la page ne répond plus : son JavaScript tourne sans fin" in messages


def test_dod_3_missing_data_is_named(page: Page, tmp_path):
    directory = make_dashboard(tmp_path, data=None)

    assert any("/interactive/candidatures/data.json" in message for message in errors_seen(page, directory))


def test_dod_4_a_blank_chart_is_caught(page: Page, tmp_path):
    directory = make_dashboard(tmp_path, app_js=APP_JS.replace("ctx.fillRect", "void"))

    assert any("canvas #evolution" in message for message in errors_seen(page, directory))


def chartjs(config: str) -> str:
    return f"""const canvas = Object.assign(document.createElement('canvas'), {{id: 'evolution'}});
new Chart(document.body.appendChild(canvas), {config});"""


D3_AXES = """const svg = d3.select('body').append('svg').attr('id', 'repartition').attr('width', 400).attr('height', 200);
const x = d3.scaleBand().domain(['Paris', 'Lyon']).range([30, 390]);
const y = d3.scaleLinear().domain([0, 200]).range([180, 10]);
svg.append('g').attr('transform', 'translate(0,180)').call(d3.axisBottom(x));
svg.append('g').attr('transform', 'translate(30,0)').call(d3.axisLeft(y));
"""

D3_BARS = """svg.selectAll('rect').data([['Paris', 120], ['Lyon', 80]]).join('rect')
    .attr('x', d => x(d[0])).attr('width', x.bandwidth()).attr('y', d => y(d[1])).attr('height', d => 180 - y(d[1]));"""

# Why: Plot n'est pas servi hors réseau ; on reproduit le svg qu'il laisse quand ses marques sont vides.
EMPTY_PLOT = """document.body.insertAdjacentHTML('beforeend', `<svg class="plot-d6a7b5" id="repartition" width="400" height="200">
  <g aria-label="x-axis tick"><path d="M0,0L400,0"></path></g>
  <g aria-label="y-axis tick label"><text>100</text></g>
  <g aria-label="bar"></g>
</svg>`);"""


BLANK_CANVAS = "graphique canvas #evolution affiché sans aucun tracé"
BLANK_SVG = "graphique svg #repartition affiché sans aucun tracé"


@pytest.mark.parametrize(
    ("app_js", "errors"),
    [
        (chartjs("{type: 'bar', data: {labels: ['jan', 'fév'], datasets: [{label: 'Total', data: [120, 150]}]}}"), []),
        (
            chartjs(
                "{type: 'bar', options: {indexAxis: 'y'},"
                " data: {datasets: [{label: 'Total', data: [{x: 120, y: 'Paris'}, {x: 80, y: 'Lyon'}]}]}}"
            ),
            [],
        ),
        (
            chartjs(
                "{type: 'bar', options: {parsing: {xAxisKey: 'mois', yAxisKey: 'total'}},"
                " data: {datasets: [{label: 'Total', data: [{mois: 'jan', total: 12}, {mois: 'fév', total: 30}]}]}}"
            ),
            [],
        ),
        (chartjs("{type: 'pie', data: {labels: ['a', 'b'], datasets: [{data: [3, 5]}]}}"), []),
        (
            chartjs("{type: 'bar', data: {labels: ['a', 'b'], datasets: [{label: 'Total', data: [null, NaN]}]}}"),
            [BLANK_CANVAS],
        ),
        (
            chartjs("{type: 'bar', data: {labels: ['jan', 'fév'], datasets: [{data: [120, 150]}]}}"),
            ["graphique canvas #evolution : libellé cassé « undefined »"],
        ),
        (
            chartjs(
                "{type: 'bar', data: {labels: ['jan', 'fév'],"
                " datasets: [{label: '2024', data: [120, 150]}, {label: '2025', data: [null, null]}]}}"
            ),
            ["graphique canvas #evolution : série « 2025 » sans aucune valeur"],
        ),
        (chartjs("{type: 'pie', data: {labels: ['a', 'b'], datasets: [{data: [null, NaN]}]}}"), [BLANK_CANVAS]),
        (D3_AXES + D3_BARS, []),
        (D3_AXES, [BLANK_SVG]),
        (EMPTY_PLOT, [BLANK_SVG]),
    ],
    ids=[
        "chartjs-vertical",
        "chartjs-horizontal",
        "chartjs-keyed",
        "chartjs-pie",
        "chartjs-null-nan",
        "chartjs-unlabelled-dataset",
        "chartjs-empty-series",
        "chartjs-pie-null-nan",
        "d3-axes-and-bars",
        "d3-axes-only",
        "plot-axes-only",
    ],
)
def test_dod_4_a_chart_is_judged_by_what_its_library_drew(offline_libraries: Page, tmp_path, app_js, errors):
    directory = make_dashboard(tmp_path, app_js=app_js, index=CHART_INDEX)

    assert errors_seen(offline_libraries, directory) == errors


def bars(data: str, options: str = "{}", extra: str = "") -> str:
    return chartjs(
        f"{{type: 'bar', options: {options}, data: {{labels: ['jan', 'fév'], datasets: [{{label: 'A', data: {data}}}{extra}]}}}}"
    )


PERCENT_AXIS = "{scales: {y: {min: 0, max: 1, ticks: {callback: v => v * 100 + ' %'}}}}"
SECOND_AXIS = ", {type: 'line', label: 'B', data: [0.2, 0.8], yAxisID: 'y1'}"


@pytest.mark.parametrize(
    ("app_js", "expected"),
    [
        (bars("[120, 150]", "{scales: {y: {min: 100}}}"), ["barres qui ne partent pas de zéro (axe de 100 à 150)"]),
        (
            bars("[120, 150]", "{indexAxis: 'y', scales: {x: {min: 100}}}"),
            ["barres qui ne partent pas de zéro (axe de 100 à 150)"],
        ),
        (bars("[[110, 120], [130, 150]]", "{scales: {y: {min: 100}}}"), []),
        (bars("[95, 110], base: 100", "{scales: {y: {min: 90}}}"), []),
        (chartjs("{type: 'line', data: {labels: ['a', 'b'], datasets: [{label: 'A', data: [120, 150]}]}}"), []),
        (bars("[120, 150]", extra=SECOND_AXIS), ["double axe, deux échelles différentes superposées"]),
        (bars("[120, 150]", extra=SECOND_AXIS.replace("{type", "{hidden: true, type")), []),
        (
            bars("[120, 150]", "{scales: {y: {}, y1: {display: false}}}", SECOND_AXIS),
            ["série tracée sur un axe caché, à une autre échelle"],
        ),
        (
            bars(
                "[40, 60]",
                "{scales: {y: {min: 0, max: 100}, y1: {min: 0, max: 100, ticks: {callback: v => v + ' %'}}}}",
                ", {type: 'line', label: 'B', data: [20, 80], counts: [50, 50], yAxisID: 'y1'}",
            ),
            ["double axe, deux échelles différentes superposées"],
        ),
        (bars("[95, 110]", "{datasets: {bar: {base: 100}}, scales: {y: {min: 90}}}"), []),
        (bars("[120, 150]", "{scales: {y: {stack: 'p'}, y1: {stack: 'p'}}}", SECOND_AXIS), []),
        (
            bars("[120, 150], backgroundColor: ['#1', '#2', '#3', '#4', '#5', '#6', '#7', '#8', '#9']"),
            ["9 couleurs, 8 au plus restent distinctes"],
        ),
        (bars("[12, 15]", "{scales: {y: {max: 100}}}"), ["les données n'occupent que 15% de l'axe y"]),
        (
            bars(
                "[20, 20]",
                "{scales: {x: {stacked: true}, y: {stacked: true, max: 100}}}",
                ", {label: 'B', data: [20, 20]}",
            ),
            [],
        ),
        (bars("[0.4, 0.6]", PERCENT_AXIS), ["taux sans effectif déclaré (`counts` sur la série)"]),
        (
            bars("[40, 60]", "{scales: {y: {title: {display: true, text: 'Taux (%)'}}}}"),
            ["taux sans effectif déclaré (`counts` sur la série)"],
        ),
        (bars("[0, 0]", "{scales: {y: {beginAtZero: true, max: 0}}}"), []),
        (bars("[0.4, 0.6], counts: [50, 8]", PERCENT_AXIS), ["taux calculé sur un effectif de 8, sous 10"]),
        (bars("[0.4, null], counts: [50, null]", PERCENT_AXIS), []),
        (bars("[0.4, 0.6], counts: ['50', '1 204']", PERCENT_AXIS), []),
        (
            bars("[0.4, 0.6], counts: ['50', 'n/a']", PERCENT_AXIS),
            ["taux sans effectif déclaré (`counts` sur la série)"],
        ),
        (chartjs("{type: 'pie', data: {labels: ['a', 'b'], datasets: [{data: [3, 5]}]}}"), []),
    ],
    ids=[
        "truncated-bars",
        "truncated-horizontal-bars",
        "floating-bars",
        "bars-around-base-100",
        "line",
        "double-axis",
        "hidden-second-series",
        "hidden-second-axis",
        "rate-over-a-volume-on-the-same-bounds",
        "base-set-for-every-bar",
        "stacked-panels",
        "nine-colours",
        "squashed-data",
        "stacked-bars-add-up",
        "undeclared-count",
        "rate-named-by-the-axis-title",
        "all-zero-on-a-flat-axis",
        "small-count",
        "missing-rate-needs-no-count",
        "counts-written-as-text",
        "unreadable-count",
        "pie",
    ],
)
def test_a_misleading_scale_is_read_from_the_real_chart(offline_libraries: Page, tmp_path, app_js, expected):
    directory = make_dashboard(tmp_path, app_js=app_js, index=CHART_INDEX)

    with serve(directory) as url:
        issues = judge(observe(offline_libraries, url))

    assert [i["message"] for i in issues] == [f"graphique canvas #evolution : {message}" for message in expected]


def test_a_displayed_rate_is_read_with_its_count_outside_tables(page: Page, tmp_path):
    rates = """document.body.insertAdjacentHTML('beforeend', `<p>42,5 %</p><p data-count="7">30 %</p>
<p data-count="1 204">12 %</p><p data-count="n/a">8 %</p><p data-count="">9 %</p><p>en hausse de 12 %</p><p hidden>99 %</p><table><tr><td>50 %</td></tr></table>`);"""
    directory = make_dashboard(tmp_path, app_js=APP_JS + rates)

    with serve(directory) as url:
        observation = observe(page, url)

    assert observation["rates"] == [
        {"text": "42,5 %", "count": None},
        {"text": "30 %", "count": 7},
        {"text": "12 %", "count": 1204},
        {"text": "8 %", "count": None},
        {"text": "9 %", "count": None},
    ]


PLOT_LEGEND = """document.body.insertAdjacentHTML('beforeend', `<svg class="plot-d6a7b5-ramp" width="240" height="50">
  <image width="240" height="10" href="data:image/png;base64,iVBORw0KGgo="></image>
</svg>`);"""


def test_dod_13_a_plot_colour_legend_is_neither_a_chart_nor_an_empty_one(page: Page, tmp_path):
    directory = make_dashboard(tmp_path, app_js=APP_JS + PLOT_LEGEND)

    assert errors_seen(page, directory, expected_charts=1) == []
    assert errors_seen(page, directory, expected_charts=2) == ["1 graphique(s) dans la page, 2 attendu(s)"]


def tabs(inactive_data: str) -> str:
    return f"""document.body.insertAdjacentHTML('beforeend', `<svg width="16" height="16" hidden><path d="M0 0h16v16H0z"/></svg>
<section id="actif"><canvas id="a"></canvas><canvas id="b"></canvas></section>
<section id="inactif" hidden><canvas id="c"></canvas></section>`);
for (const [id, data] of [['a', [120, 150]], ['b', [80, 60]], ['c', {inactive_data}]]) {{
  new Chart(document.getElementById(id), {{type: 'bar', data: {{labels: ['jan', 'fév'], datasets: [{{label: 'Total', data}}]}}}});
}}"""


@pytest.mark.parametrize(
    ("inactive_data", "errors"),
    [("[90, 40]", []), ("[null, NaN]", ["graphique canvas #c affiché sans aucun tracé"])],
    ids=["healthy", "inactive-chart-empty"],
)
def test_dod_13_a_chart_in_an_inactive_tab_is_counted_and_its_series_judged(
    offline_libraries: Page, tmp_path, inactive_data, errors
):
    directory = make_dashboard(tmp_path, app_js=tabs(inactive_data), index=CHART_INDEX)

    assert errors_seen(offline_libraries, directory, expected_charts=3) == errors


@pytest.mark.parametrize("host", ["matomo.inclusion.gouv.fr", "matomo.inclusion.beta.gouv.fr"])
def test_dod_8_the_tracking_script_is_blocked_and_not_reported(page: Page, tmp_path, host):
    directory = make_dashboard(tmp_path, index=INDEX.replace("matomo.inclusion.beta.gouv.fr", host))
    blocked = []
    page.on("requestfailed", lambda request: blocked.append(request.url))

    assert errors_seen(page, directory, expected_charts=1) == []
    assert blocked == [f"https://{host}/js/container_TvNd7LvK.js"]
