"""Tests du verdict de qualité visuelle d'un tableau de bord (lib/dashboard_quality)."""

import fcntl
import json

import httpx
import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from lib import dashboard_quality
from lib.dashboard_quality import judge, observe, only_browser, verify
from skills.verify_dashboard.scripts import verify_dashboard

PAGE_STATE = {"charts": [], "text": "x", "overflow": 0, "error": "", "loading": ""}


def make_chart(**overrides) -> dict:
    return {
        "name": "canvas #evolution",
        "width": 600,
        "height": 300,
        "painted": True,
        "empty_series": [],
        "labels": ["jan", "fév", "Candidatures"],
        **overrides,
    }


def make_observation(**overrides) -> dict:
    return {
        "errors": [],
        "failed_requests": [],
        "timed_out": False,
        "frozen": False,
        "charts": [make_chart()],
        "text": "Candidatures par mois\n1 204 candidatures",
        "overflow": 0,
        "error": "",
        "loading": "",
        **overrides,
    }


def errors(issues: list[dict]) -> list[str]:
    return [i["message"] for i in issues if i["severity"] == "error"]


def test_dod_1_a_healthy_dashboard_has_no_issue():
    assert judge(make_observation(), expected_charts=1) == []


@pytest.mark.parametrize(
    "message",
    ["Uncaught TypeError: Cannot read properties of undefined (reading 'map')", "Erreur de chargement"],
)
def test_dod_2_a_javascript_error_fails_and_is_quoted(message):
    assert any(message in m for m in errors(judge(make_observation(errors=[message]))))


@pytest.mark.parametrize(
    ("kind", "text", "kept"),
    [
        ("error", "boom", True),
        ("warning", "dépréciée", False),
        ("error", "Failed to load resource: 404 (Not Found)", False),
        (
            "error",
            "Access to font at 'https://inclusion.gouv.fr/static/dsfr/dist/fonts/Marianne-Bold.woff2' from origin "
            "'http://127.0.0.1:33801' has been blocked by CORS policy: No 'Access-Control-Allow-Origin' header",
            False,
        ),
    ],
)
def test_dod_2_console_errors_are_kept_but_network_echoes_are_not(mocker, kind, text, kept):
    collected = []

    dashboard_quality.on_console(collected, mocker.Mock(type=kind, text=text))

    assert collected == ([text] if kept else [])


@pytest.mark.parametrize("url", ["http://127.0.0.1:1/interactive/tdb/data.json", "https://cdn.x/chart.js"])
def test_dod_3_a_missing_file_fails_and_is_named(url):
    issues = judge(make_observation(failed_requests=[{"url": url, "reason": "HTTP 404", "type": "script"}]))

    assert any(url in m for m in errors(issues))


def test_dod_3_failed_responses_and_requests_are_recorded(mocker):
    failed = []
    fetch = mocker.Mock(resource_type="fetch")

    dashboard_quality.on_response(failed, mocker.Mock(url="http://h/data.json", status=404, request=fetch))
    dashboard_quality.on_response(failed, mocker.Mock(url="http://h/app.js", status=200, request=fetch))
    dashboard_quality.on_request_failed(
        failed, mocker.Mock(url="https://cdn.x/d3.js", failure="net::ERR_FAILED", resource_type="script")
    )

    assert failed == [
        {"url": "http://h/data.json", "reason": "HTTP 404", "type": "fetch"},
        {"url": "https://cdn.x/d3.js", "reason": "net::ERR_FAILED", "type": "script"},
    ]


@pytest.mark.parametrize(
    ("resource_type", "severity"),
    [
        ("font", "warning"),
        ("image", "warning"),
        ("media", "warning"),
        ("script", "error"),
        ("stylesheet", "error"),
        ("fetch", "error"),
    ],
)
def test_dod_3_a_missing_font_image_or_media_is_a_warning_anything_else_an_error(mocker, resource_type, severity):
    failed = []

    dashboard_quality.on_request_failed(
        failed, mocker.Mock(url="https://cdn.x/f", failure="net::ERR_FAILED", resource_type=resource_type)
    )
    dashboard_quality.on_response(
        failed, mocker.Mock(url="http://h/f", status=404, request=mocker.Mock(resource_type=resource_type))
    )

    assert [i["severity"] for i in judge(make_observation(failed_requests=failed))] == [severity, severity]


def test_dod_4_a_chart_without_any_mark_fails():
    blank = make_chart(name="canvas #vide", painted=False)

    assert any("canvas #vide" in m for m in errors(judge(make_observation(charts=[blank]))))


@pytest.mark.parametrize(
    ("chart", "expected"),
    [
        (make_chart(empty_series=["2025"]), ["graphique canvas #evolution : série « 2025 » sans aucune valeur"]),
        (
            make_chart(labels=["jan", "undefined", "undefined"]),
            ["graphique canvas #evolution : libellé cassé « undefined »"],
        ),
        (
            make_chart(labels=["NaN", "null"]),
            [
                "graphique canvas #evolution : libellé cassé « NaN »",
                "graphique canvas #evolution : libellé cassé « null »",
            ],
        ),
        (make_chart(labels=["Taux de nullité", "Undefined behaviour"]), []),
    ],
    ids=["empty-series", "undefined-label", "nan-and-null-labels", "whole-words-only"],
)
def test_dod_5_a_chartjs_series_or_label_drawn_in_the_canvas_is_judged(chart, expected):
    assert errors(judge(make_observation(charts=[chart]))) == expected


def test_dod_4_fewer_charts_than_expected_fails():
    assert any("1 graphique(s) dans la page, 3 attendu(s)" in m for m in errors(judge(make_observation(), 3)))


@pytest.mark.parametrize("value", ["NaN", "undefined", "null", "[object Object]"])
def test_dod_5_a_broken_value_on_screen_fails_and_is_quoted(value):
    issues = judge(make_observation(text=f"Taux d'embauche : {value} %"))

    assert any(f"« {value} »" in m for m in errors(issues))


def test_dod_6_horizontal_overflow_fails():
    assert any("déborde" in m for m in errors(judge(make_observation(overflow=240))))


def test_dod_6_a_page_without_text_fails():
    assert any("aucun texte" in m for m in errors(judge(make_observation(text="  \n "))))


def test_dod_8_the_tracking_script_is_never_a_problem(mocker):
    failed = []

    dashboard_quality.on_request_failed(
        failed, mocker.Mock(url="https://matomo.inclusion.beta.gouv.fr/js/container.js", failure="net::ERR_FAILED")
    )

    assert failed == []


def test_dod_9_live_data_is_a_warning_not_a_failure():
    live = {"url": "http://127.0.0.1:1/api/query", "reason": "HTTP 404", "type": "fetch"}

    issues = judge(make_observation(failed_requests=[live]))

    assert errors(issues) == []
    assert [i["message"] for i in issues] == ["données en direct non vérifiées : http://127.0.0.1:1/api/query"]


@pytest.mark.parametrize(
    ("overrides", "quoted"),
    [
        ({"error": "Impossible de contacter le serveur"}, "Impossible de contacter le serveur"),
        ({"loading": "Chargement…"}, "Chargement…"),
    ],
)
def test_dod_10_an_error_block_or_a_stuck_loader_fails(overrides, quoted):
    assert any(quoted in m for m in errors(judge(make_observation(**overrides))))


def test_dod_11_a_dashboard_without_index_fails_without_crashing(tmp_path):
    assert verify(str(tmp_path)) == {
        "target": str(tmp_path),
        "passed": False,
        "issues": [{"severity": "error", "message": "index.html introuvable"}],
    }


def test_dod_11_an_unknown_slug_is_looked_up_in_the_dashboards_folder(tmp_path, mocker):
    mocker.patch.object(dashboard_quality.config, "INTERACTIVE_DIR", tmp_path)

    assert verify("inconnu")["issues"] == [{"severity": "error", "message": "index.html introuvable"}]


def test_dod_12_a_page_still_loading_after_the_delay_fails():
    assert any("délai dépassé" in m for m in errors(judge(make_observation(timed_out=True))))


def test_dod_12_observe_reports_a_timeout_instead_of_raising(mocker):
    page = mocker.MagicMock()
    page.goto.side_effect = PlaywrightTimeout("30000ms exceeded")
    page.evaluate.return_value = PAGE_STATE

    observation = observe(page, "http://127.0.0.1:1/interactive/tdb/")

    assert observation["timed_out"] is True
    page.goto.assert_called_once_with("http://127.0.0.1:1/interactive/tdb/", wait_until="networkidle", timeout=30_000)


def test_a_page_that_stops_answering_fails_without_being_read(mocker):
    page = mocker.MagicMock()
    page.wait_for_function.side_effect = PlaywrightTimeout("5000ms exceeded")

    observation = observe(page, "http://127.0.0.1:1/interactive/tdb/")

    page.evaluate.assert_not_called()
    assert errors(judge(observation, expected_charts=1)) == ["la page ne répond plus : son JavaScript tourne sans fin"]


def test_dod_13_no_chart_expected_means_no_minimum():
    assert judge(make_observation(charts=[])) == []


@pytest.mark.parametrize("text", ["Taux de nullité : 3 %", "Undefined behaviour", "NaNterre", "nullement"])
def test_dod_13_broken_values_are_whole_words_only(text):
    assert judge(make_observation(text=text)) == []


def test_dod_13_a_repeated_broken_value_is_reported_once_with_its_count():
    issues = judge(make_observation(text="NaN\nNaN\nNaN"))

    assert errors(issues) == ["valeur cassée affichée : « NaN » (×3)"]


def test_observe_blocks_tracking_and_merges_what_the_page_shows(mocker):
    page = mocker.MagicMock()
    page.evaluate.return_value = PAGE_STATE

    observation = observe(page, "http://127.0.0.1:1/interactive/tdb/")

    page.route.assert_called_once()
    assert observation == make_observation(charts=[], text="x")


def test_verify_serves_the_dashboard_folder_and_judges_it(tmp_path, mocker):
    (tmp_path / "tdb").mkdir()
    (tmp_path / "tdb" / "index.html").write_text("<h1>Mon TDB</h1>")
    mocker.patch.object(dashboard_quality, "sync_playwright")
    mocker.patch.object(dashboard_quality.config, "WORKDIR_ROOT", tmp_path)
    served = {}

    def fake_observe(page, url):
        with pytest.raises(TimeoutError), only_browser(wait=0):
            pytest.fail("un second navigateur a démarré")
        served["index"] = httpx.get(url, timeout=5).text
        served["api"] = httpx.get(url.replace("/interactive/tdb/", "/api/query"), timeout=5).status_code
        return make_observation()

    mocker.patch.object(dashboard_quality, "observe", side_effect=fake_observe)

    result = verify(str(tmp_path / "tdb"), expected_charts=1)

    assert result == {"target": str(tmp_path / "tdb"), "passed": True, "issues": []}
    assert served == {"index": "<h1>Mon TDB</h1>", "api": 404}


def test_a_verification_waits_for_the_browser_of_another_one(tmp_path, mocker):
    mocker.patch.object(dashboard_quality.config, "WORKDIR_ROOT", tmp_path)
    with open(tmp_path / "verify_dashboard.lock", "w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        sleep = mocker.patch.object(
            dashboard_quality.time, "sleep", side_effect=lambda _: fcntl.flock(other, fcntl.LOCK_UN)
        )

        with only_browser():
            sleep.assert_called_once()


@pytest.mark.parametrize(("passed", "exit_code"), [(True, 0), (False, 1)])
def test_dod_1_the_command_prints_the_verdict_and_exits_on_it(mocker, capsys, passed, exit_code):
    result = {"target": "mon-tdb", "passed": passed, "issues": []}
    verify_mock = mocker.patch.object(verify_dashboard, "verify", return_value=result)
    mocker.patch("sys.argv", ["verify_dashboard.py", "mon-tdb", "--expect-charts", "2"])

    with pytest.raises(SystemExit) as exit_info:
        verify_dashboard.main()

    assert exit_info.value.code == exit_code
    assert json.loads(capsys.readouterr().out) == result
    verify_mock.assert_called_once_with("mon-tdb", 2)


@pytest.mark.parametrize(
    "error",
    [
        PlaywrightError("BrowserType.launch: Executable doesn't exist at /app/.playwright/chromium_headless_shell"),
        TimeoutError("une autre vérification occupe le navigateur"),
    ],
)
def test_dod_14_a_browser_that_cannot_run_exits_2_without_a_verdict(mocker, capsys, error):
    mocker.patch.object(verify_dashboard, "verify", side_effect=error)
    mocker.patch("sys.argv", ["verify_dashboard.py", "mon-tdb"])

    with pytest.raises(SystemExit) as exit_info:
        verify_dashboard.main()

    output = capsys.readouterr()
    assert exit_info.value.code == 2
    assert output.out == ""
    assert f"audit impossible, aucun verdict : {error}" in output.err
