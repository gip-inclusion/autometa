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
LONG_NAME = "Association intermédiaire pour l'insertion professionnelle et sociale des habitants du bassin"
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

        def open_with(rows: list[dict], **metadata) -> dict:
            data = {"metadata": {"generated_at": "2026-01-02", "last_month": MONTHS[-1], **metadata}, "rows": rows}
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


def test_a_rate_shows_its_count_and_declares_it_to_the_visual_check(page: Page, open_template):
    open_template(make_rows())

    page.evaluate("""() => {
        renderKpis(document.getElementById('kpis'), [
            {label: 'Taux', value: 0.4, previous: 0.5, comparison: 'vs 2024', format: formatPercent, count: 42},
        ]);
        updateChart(Chart.getChart('evolution'), ['2025'], [{label: 'Taux', data: [0.4], counts: [42]}]);
    }""")

    expect(page.locator(".kpi")).to_contain_text("Effectif : 42")
    expect(page.locator(".kpi-value")).to_have_attribute("data-count", "42")
    tooltip = """() => {
        const chart = Chart.getChart('evolution');
        const item = {dataset: chart.data.datasets[0], dataIndex: 0, raw: 0.4};
        return chart.options.plugins.tooltip.callbacks.label(item);
    }"""
    assert page.evaluate(tooltip).endswith("(effectif : 42)")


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


def test_a_total_says_how_many_months_were_measured(page: Page, open_template):
    open_template(make_rows(months=[m for m in MONTHS if not "2025-03" <= m <= "2025-06"]))

    expect(page.locator(".kpi h2").first).to_have_text("Visites sur 8 mois mesurés sur 12")
    expect(page.locator("#breakdown-title")).to_have_text("Visites par appareil sur 8 mois mesurés sur 12")


def hide(rows: list[dict], devices: tuple[str, ...], months: list[str] = MONTHS) -> list[dict]:
    return [{**r, "visits": None} if r["device"] in devices and r["month"] in months else r for r in rows]


@pytest.mark.parametrize(
    ("devices", "label"),
    [
        (("Ordinateur", "Smartphone", "Tablette"), "Visites sur 8 mois mesurés sur 12"),
        (("Tablette",), "Visites sur 12 mois (données partielles)"),
    ],
    ids=["whole-months", "one-category"],
)
def test_a_total_says_when_values_are_null(page: Page, open_template, devices, label):
    open_template(hide(make_rows(), devices, ["2025-03", "2025-04", "2025-05", "2025-06"]))

    expect(page.locator(".kpi h2").first).to_have_text(label)


def test_a_category_hidden_all_along_is_named_instead_of_drawn_empty(page: Page, open_template):
    observation = open_template(hide(make_rows(), ("Tablette",)))

    assert errors(observation) == []
    assert [d["label"] for d in datasets(page, "evolution")] == ["Ordinateur", "Smartphone"]
    assert None not in datasets(page, "breakdown")[0]["data"]
    expect(page.locator("#evolution-undrawn")).to_have_text("Non tracé, valeurs manquantes : Tablette")


def test_nothing_is_said_about_undrawn_series_when_all_are_drawn(page: Page, open_template):
    open_template(make_rows())

    expect(page.locator("#evolution-undrawn")).to_be_hidden()


@pytest.mark.parametrize(
    ("period", "previous_period", "year_before"),
    [("12", "▲ +5,8", "▲ +5,7"), ("3", "▲ +1,4", "▲ +5,7")],
)
def test_each_figure_is_compared_to_the_period_it_names(
    page: Page, open_template, period, previous_period, year_before
):
    open_template(make_rows())
    page.get_by_label("Période").select_option(period)

    expect(page.locator(".kpi-trend").nth(0)).to_contain_text(previous_period)
    expect(page.locator(".kpi-trend").nth(1)).to_contain_text(year_before)


def test_data_without_a_last_month_fails_loudly(page: Page, open_template):
    observation = open_template(make_rows(), last_month=None)

    assert any("metadata.last_month manquant" in error for error in errors(observation))
    expect(page.locator("#error")).to_be_visible()
    expect(page.locator("#empty")).to_be_hidden()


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
        ({"value": -50, "previous": -100, "better": "up"}, "▲ +50", "good"),
        ({"value": -150, "previous": -100, "better": "up"}, "▼ -50", "bad"),
        ({"value": 110, "previous": 0, "better": "up"}, "Pas de comparaison possible", ""),
        ({"value": 110, "previous": None, "better": "up"}, "Pas de comparaison possible", ""),
        ({"value": 0.4, "previous": 0.5, "better": "up", "format": "formatPercent"}, "▼ -10 points vs avant", "bad"),
        ({"value": 0.51, "previous": 0.5, "better": "up", "format": "formatPercent"}, "▲ +1 point vs avant", "good"),
        ({"value": 0.1, "previous": 0, "better": "up", "format": "formatPercent"}, "▲ +10 points vs avant", "good"),
    ],
)
def test_a_figure_colours_its_change_by_what_is_good_for_it(page: Page, open_template, kpi, text, tone):
    open_template(make_rows())
    page.evaluate(
        """({format, ...kpi}) => {
            const formats = {formatNumber, formatPercent};
            renderKpis(document.getElementById('kpis'), [{...kpi, format: formats[format]}]);
        }""",
        {"label": "Délai", "comparison": "vs avant", **kpi},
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


def test_autres_comes_last_even_when_it_is_the_largest(page: Page, open_template):
    open_template(make_rows(devices=("Autres", "Smartphone", "Tablette")))

    labels = page.evaluate("Chart.getChart('breakdown').data.labels")
    assert labels == ["Smartphone", "Tablette", "Autres"]
    assert [d["label"] for d in datasets(page, "evolution")] == labels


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
    expect(page.locator("#results")).to_be_hidden()
    expect(page.locator("#error")).to_be_hidden()


def add_chart(page: Page, options: dict, labels: list[str], series: list[dict], width: int = 380) -> None:
    page.evaluate(
        """([{format, ...options}, labels, series, width]) => {
            const canvas = element('canvas', {id: 'extra'});
            const parent = element('div', {}, canvas);
            parent.style.width = `${width}px`;
            document.body.append(parent);
            const formats = {formatNumber, formatPercent};
            updateChart(createChart(canvas, {...options, format: formats[format]}), labels, series);
        }""",
        [options, labels, series, width],
    )


def test_an_outage_in_the_last_months_stays_visible(page: Page, open_template):
    open_template(make_rows(months=MONTHS[:-2]))

    assert datasets(page, "evolution")[0]["data"][-2:] == [None, None]
    expect(page.locator(".kpi h2").nth(1)).to_have_text("Visites en déc. 2025")
    expect(page.locator(".kpi-value").nth(1)).to_have_text("–")


def test_a_null_value_is_not_a_zero(page: Page, open_template):
    rows = make_rows()
    rows[-3]["visits"] = None
    open_template(rows)

    series = {d["label"]: d["data"][-1] for d in datasets(page, "evolution")}
    assert series == {"Ordinateur": None, "Smartphone": 223, "Tablette": 123}
    expect(page.locator(".kpi-value").nth(1)).to_have_text("–")
    expect(page.locator(".kpi-trend").first).to_contain_text("Pas de comparaison possible")


def test_a_category_absent_from_a_measured_month_is_a_zero(page: Page, open_template):
    open_template(make_rows()[:-1])

    assert {d["label"]: d["data"][-1] for d in datasets(page, "evolution")}["Tablette"] == 0


def test_an_existing_autres_category_is_counted_once(page: Page, open_template):
    rows = make_rows(devices=("Autres", *(f"Appareil {i}" for i in range(9))))
    open_template(rows)

    assert [d["label"] for d in datasets(page, "evolution")].count("Autres") == 1
    assert page.locator("#filter-device option", has_text="Autres").count() == 1
    assert sum(datasets(page, "breakdown")[0]["data"]) == sum(r["visits"] for r in rows if r["month"] >= "2025")


def test_the_table_keeps_the_real_names_behind_autres(page: Page, open_template):
    open_template(make_rows(devices=[f"Appareil {i}" for i in range(10)]))
    page.locator("#filter-device").select_option("Autres")
    page.get_by_label("Période").select_option("3")

    assert sorted(first_cells(page, 2)) == sorted(["Appareil 7", "Appareil 8", "Appareil 9"] * 3)


@pytest.mark.parametrize(("category", "label"), [(67, "67"), (0, "0"), (None, "Non renseigné")])
def test_a_category_that_is_not_text_can_be_filtered(page: Page, open_template, category, label):
    open_template(make_rows(devices=(category, 68)))
    page.locator("#filter-device").select_option(label)

    assert [d["label"] for d in datasets(page, "evolution")] == [label]
    assert set(first_cells(page, 2)) == {label}


def test_a_rate_chart_writes_percentages(page: Page, open_template):
    open_template(make_rows())
    series = [{"label": "Taux", "data": [0.02, 0.05, 0.12], "color": "navy"}]
    add_chart(page, {"type": "line", "format": "formatPercent"}, ["a", "b", "c"], series)

    ticks, tooltip = page.evaluate("""() => {
        const chart = Chart.getChart('extra');
        const {label} = chart.options.plugins.tooltip.callbacks;
        return [chart.scales.y.ticks.map(t => t.label), label({dataset: chart.data.datasets[0], raw: 0.12})];
    }""")
    assert len(set(ticks)) == len(ticks)
    assert tooltip.replace("\u202f", " ").replace("\xa0", " ") == "Taux : 12 %"


def test_every_bar_series_has_a_filled_legend_marker(page: Page, open_template):
    open_template(make_rows())
    names = [f"s{i}" for i in range(8)]
    styles = page.evaluate("names => [...seriesStyles(names).values()]", names)
    series = [{"label": name, "data": [1], **style} for name, style in zip(names, styles, strict=True)]
    add_chart(page, {"type": "bar", "legend": True}, ["a"], series)

    assert page.evaluate("Chart.getChart('extra').legend.legendItems.map(i => i.pointStyle)") == ["rect"] * 8


def test_horizontal_bars_keep_every_name_in_full(page: Page, open_template):
    open_template(make_rows())
    names = [f"{LONG_NAME} {i}" for i in range(15)]
    add_chart(page, {"type": "bar", "horizontal": True}, names, [{"label": "Total", "data": [1] * 15, "color": "navy"}])

    drawn = page.evaluate("""() => {
        const {scales: {y}, ctx} = Chart.getChart('extra');
        ctx.font = Chart.helpers.toFont(y.options.ticks.font).string;
        const widest = Math.max(...y.ticks.flatMap(t => t.label).map(line => ctx.measureText(line).width));
        return {labels: y.ticks.map(t => t.label.join(' ')), fits: widest <= y.width,
                band: y.height / y.ticks.length, lines: y.ticks[0].label.length};
    }""")
    assert drawn["labels"] == names
    assert drawn["fits"]
    assert drawn["band"] >= drawn["lines"] * 14


@pytest.mark.parametrize(
    ("label", "lines"),
    [
        ("Ordinateur", ["Ordinateur"]),
        ("", [""]),
        ("Entreprise d'insertion du bassin", ["Entreprise d'insertion", "du bassin"]),
        ("x" * 30, ["x" * 24, "x" * 6]),
    ],
)
def test_a_long_name_wraps_without_losing_text(page: Page, open_template, label, lines):
    open_template(make_rows())

    assert page.evaluate("label => wrapLabel(label)", label) == lines


def test_a_long_option_does_not_widen_a_phone_page(page: Page, open_template):
    page.set_viewport_size({"width": 375, "height": 800})

    assert errors(open_template(make_rows(devices=(LONG_NAME, "Smartphone")))) == []


def test_print_shows_every_row_then_restores_the_page(page: Page, open_template):
    open_template(make_rows())
    page.get_by_role("button", name="Suivant").click()

    page.evaluate("window.dispatchEvent(new Event('beforeprint'))")
    expect(page.locator("#details tbody tr")).to_have_count(36)
    expect(page.locator(".pager")).to_be_hidden()

    page.evaluate("window.dispatchEvent(new Event('afterprint'))")
    expect(page.locator("#details tbody tr")).to_have_count(11)


@pytest.mark.parametrize(
    ("width", "legend"),
    [(375, "Association interméd…bitants du bassin 1"), (1280, f"{LONG_NAME} 1")],
    ids=["phone", "desktop"],
)
def test_the_legend_shortens_a_long_name_on_a_phone_only(page: Page, open_template, width, legend):
    page.set_viewport_size({"width": width, "height": 800})
    open_template(make_rows(devices=(f"{LONG_NAME} 1", f"{LONG_NAME} 2")))

    texts, fits = page.evaluate("""() => {
        const {legend, width} = Chart.getChart('evolution');
        return [legend.legendItems.map(i => i.text), legend.legendHitBoxes.every(b => b.left >= 0 && b.left + b.width <= width)];
    }""")
    assert texts == [legend, f"{legend[:-1]}2"]
    assert fits
