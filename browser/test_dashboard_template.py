"""Les composants du gabarit de TDB, joués dans Chromium sur une copie du gabarit avec ses propres données."""

import json
import shutil
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from lib.dashboard_quality import judge, observe, serve

pytestmark = pytest.mark.browser

REPO = Path(__file__).resolve().parent.parent
MONTHS = [f"{year}-{month:02d}" for year in (2024, 2025) for month in range(1, 13)]
INJECTION = '<img src=x onerror="window.injected = true">'


def make_rows(devices=("Ordinateur", "Smartphone", "Tablette"), months=MONTHS) -> list[dict]:
    return [
        {"month": month, "device": device, "visits": 100 * (len(devices) - d) + m}
        for m, month in enumerate(months)
        for d, device in enumerate(devices)
    ]


@pytest.fixture
def open_template(page: Page, tmp_path):
    page.route("**/container_*.js", lambda route: route.fulfill(body="", content_type="application/javascript"))
    page.route("https://inclusion.gouv.fr/**", lambda route: route.abort())
    # Why: l'en-tête CORS est exigé par `integrity` ; un fichier différent de celui du CDN serait refusé.
    page.route(
        "https://cdn.jsdelivr.net/npm/chart.js@4.5.1/dist/chart.umd.js",
        lambda route: route.fulfill(
            path=REPO / "browser" / "fixtures" / "chart.umd.js", headers={"Access-Control-Allow-Origin": "*"}
        ),
    )
    directory = tmp_path / "interactive" / "gabarit"
    shutil.copytree(REPO / "docs" / "dashboard-template", directory)

    with serve(directory) as url:

        def open_with(rows: list[dict]) -> dict:
            data = {"metadata": {"generated_at": "2026-01-02"}, "rows": rows}
            (directory / "data.json").write_text(json.dumps(data))
            return observe(page, url)

        yield open_with


def datasets(page: Page, chart: str) -> list[dict]:
    return page.evaluate(
        "id => Chart.getChart(id).data.datasets.map(d => ({label: d.label, data: d.data, color: d.borderColor}))", chart
    )


def errors(observation: dict) -> list[str]:
    return [i["message"] for i in judge(observation, expected_charts=2) if i["severity"] == "error"]


def first_cells(page: Page, column: int) -> list[str]:
    return page.locator(f"#details tbody td:nth-child({column})").all_inner_texts()


def test_the_template_passes_the_visual_check(open_template):
    assert errors(open_template(make_rows())) == []


def test_a_filter_updates_figures_charts_and_table_together(page: Page, open_template):
    open_template(make_rows())
    before = page.locator(".kpi-value").first.inner_text()

    page.get_by_label("Période").select_option("3")
    page.locator("#filter-device").select_option("Tablette")

    expect(page.locator(".kpi h2").first).to_have_text("Visites sur 3 mois")
    assert page.locator(".kpi-value").first.inner_text() != before
    assert [(d["label"], d["data"]) for d in datasets(page, "evolution")] == [("Tablette", [121, 122, 123])]
    assert datasets(page, "breakdown")[0]["data"] == [366]
    assert first_cells(page, 2) == ["Tablette"] * 3


def test_a_filter_never_recolours_the_remaining_series(page: Page, open_template):
    open_template(make_rows())
    colours = {d["label"]: d["color"] for d in datasets(page, "evolution")}
    assert len(set(colours.values())) == 3

    page.locator("#filter-device").select_option("Tablette")

    assert datasets(page, "evolution")[0]["color"] == colours["Tablette"]


def test_a_chosen_sort_survives_a_filter(page: Page, open_template):
    open_template(make_rows())
    page.get_by_role("button", name="Visites", exact=True).click()
    page.get_by_role("button", name="Visites", exact=True).click()

    page.get_by_label("Période").select_option("3")

    expect(page.locator("th[aria-sort='ascending']")).to_have_text("Visites")
    values = [int(v) for v in first_cells(page, 3)]
    assert len(values) == 9
    assert values == sorted(values)


def test_the_table_is_paginated(page: Page, open_template):
    open_template(make_rows())
    expect(page.locator("#details tbody tr")).to_have_count(25)

    page.get_by_role("button", name="Suivant").click()

    expect(page.locator("#details tbody tr")).to_have_count(11)
    expect(page.get_by_role("button", name="Suivant")).to_be_disabled()


def test_a_month_without_any_row_breaks_the_line(page: Page, open_template):
    open_template(make_rows(months=[m for m in MONTHS if m != "2025-11"]))

    assert datasets(page, "evolution")[0]["data"].index(None) == 10


@pytest.mark.parametrize("missing", ["2024-06", "2025-11"], ids=["reference-period", "shown-period"])
def test_an_incomplete_period_is_not_compared(page: Page, open_template, missing):
    open_template(make_rows(months=[m for m in MONTHS if m != missing]))

    expect(page.locator(".kpi-trend").first).to_contain_text("Pas de comparaison possible")


def test_external_text_is_never_read_as_html(page: Page, open_template):
    open_template(make_rows(devices=(INJECTION, "Smartphone")))

    assert INJECTION in first_cells(page, 2)
    assert page.evaluate("window.injected") is None


@pytest.mark.parametrize(
    ("kpi", "text", "tone"),
    [
        ({"value": 110, "previous": 100, "better": "up"}, "▲ +10", "good"),
        ({"value": 110, "previous": 100, "better": "down"}, "▲ +10", "bad"),
        ({"value": 90, "previous": 100, "better": "down"}, "▼ -10", "good"),
        ({"value": 110, "previous": 100}, "▲ +10", ""),
        ({"value": 100, "previous": 100, "better": "up"}, "= vs avant", ""),
        ({"value": 110, "previous": 0, "better": "up"}, "Pas de comparaison possible", ""),
        ({"value": 110, "previous": None, "better": "up"}, "Pas de comparaison possible", ""),
    ],
)
def test_a_figure_colours_its_change_by_what_is_good_for_it(page: Page, open_template, kpi, text, tone):
    open_template(make_rows())
    page.evaluate(
        "kpi => renderKpis(document.getElementById('kpis'), [kpi])", {"label": "Délai", "comparison": "vs avant", **kpi}
    )

    trend = page.locator(".kpi-trend")
    expect(trend).to_contain_text(text)
    assert trend.get_attribute("class").split() == ["kpi-trend", *([tone] if tone else [])]


def test_beyond_the_limit_the_smallest_categories_merge(page: Page, open_template):
    open_template(make_rows())
    merged = page.evaluate(
        "topAndOthers(Array.from({length: 20}, (_, i) => ({nom: `n${i}`, total: i})), 'total', 'nom')"
    )

    assert len(merged) == 15
    assert merged[0] == {"nom": "n19", "total": 19}
    assert merged[-1] == {"nom": "Autres", "total": sum(range(6))}


def test_print_writes_the_active_filters(page: Page, open_template):
    open_template(make_rows())
    page.locator("#filter-device").select_option("Tablette")
    page.emulate_media(media="print")

    expect(page.locator(".filters-summary")).to_be_visible()
    expect(page.locator(".filters-summary")).to_have_text("Période : 12 derniers mois · Appareil : Tablette")
    expect(page.locator("#filter-device")).to_be_hidden()


def test_the_page_fits_a_phone(page: Page, open_template):
    page.set_viewport_size({"width": 375, "height": 800})

    assert errors(open_template(make_rows())) == []


def test_no_row_says_so_instead_of_drawing_empty_charts(page: Page, open_template):
    open_template([])

    expect(page.locator("#empty")).to_be_visible()
    expect(page.locator("#error")).to_be_hidden()
