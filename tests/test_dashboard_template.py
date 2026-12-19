"""Le gabarit de TDB : données produites par son cron, scripts externes figés."""

import datetime
import importlib.util
import json
import re
from pathlib import Path

import pytest

from lib.query import QueryResult

DOCS = Path(__file__).parent.parent / "docs"
EXTERNAL_SCRIPT = re.compile(r'<script src="https://[^>]*>')


def load_cron():
    spec = importlib.util.spec_from_file_location("template_cron", DOCS / "dashboard-template" / "cron.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_cron_leaves_out_the_month_in_progress(tmp_path, monkeypatch, mocker):
    monkeypatch.chdir(tmp_path)
    cron = load_cron()
    months = {
        "2025-11": [],
        "2025-12": [{"label": "Ordinateur", "nb_visits": 12}, {"label": "Smartphone", "nb_visits": 7}],
        "2026-01": [{"label": "Ordinateur", "nb_visits": 3}],
    }
    mocker.patch.object(cron, "datetime", mocker.MagicMock(wraps=datetime)).date.today.return_value = datetime.date(
        2026, 1, 15
    )
    mocker.patch.object(cron, "query_matomo", return_value=QueryResult(success=True, data=months))

    cron.main()

    data = json.loads((tmp_path / "data.json").read_text())
    assert data["metadata"]["generated_at"] == "2026-01-15"
    assert data["metadata"]["last_month"] == "2025-12"
    assert data["rows"] == [
        {"month": "2025-12", "device": "Ordinateur", "visits": 12},
        {"month": "2025-12", "device": "Smartphone", "visits": 7},
    ]


def test_the_cron_still_expects_a_last_month_without_data(tmp_path, monkeypatch, mocker):
    monkeypatch.chdir(tmp_path)
    cron = load_cron()
    months = {"2025-11": [{"label": "Ordinateur", "nb_visits": 12}], "2025-12": []}
    mocker.patch.object(cron, "datetime", mocker.MagicMock(wraps=datetime)).date.today.return_value = datetime.date(
        2026, 1, 31
    )
    mocker.patch.object(cron, "query_matomo", return_value=QueryResult(success=True, data=months))

    cron.main()

    assert json.loads((tmp_path / "data.json").read_text())["metadata"]["last_month"] == "2025-12"


@pytest.mark.parametrize("document", ["dashboard-template/index.html", "interactive-dashboards.md"])
def test_external_scripts_are_pinned_and_checked(document):
    scripts = EXTERNAL_SCRIPT.findall((DOCS / document).read_text())
    assert scripts
    for script in scripts:
        assert re.search(r"@\d+\.\d+\.\d+/", script), script
        assert 'integrity="sha384-' in script, script
        assert 'crossorigin="anonymous"' in script, script
