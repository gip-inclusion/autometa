"""Les scripts des skills de tableaux de bord : options des déclinaisons, liste des publications."""

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

SKILLS = Path(__file__).parent.parent / "skills"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_cli", SKILLS / name / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def runtime(monkeypatch, mocker):
    mocker.patch("web.dashboard_target.choose")
    mocker.patch("web.dashboard_target.add_created")
    monkeypatch.setenv("AUTOMETA_CONVERSATION_ID", "conv-1")
    monkeypatch.setenv("AUTOMETA_USER_EMAIL", "bob@x")


def _run(module, argv, monkeypatch):
    monkeypatch.setattr("sys.argv", ["x", *argv])
    module.main()


def _updated(mocker, cli):
    return mocker.patch.object(
        cli,
        "update_dashboard",
        return_value=mocker.Mock(slug="multi", originating_user_email="a@x", updater_email="bob@x", fields_changed=[]),
    )


def test_dod_7_add_variant_declares_key_and_label(runtime, monkeypatch, mocker, capsys):
    cli = _load("update_dashboard")
    _updated(mocker, cli)
    add = mocker.patch.object(cli, "add_variant", return_value={"key": "67", "label": "Bas-Rhin", "token": "t"})
    mocker.patch.object(cli, "list_variants", side_effect=[[], [{"key": "67", "label": "Bas-Rhin", "token": "t"}]])

    _run(cli, ["--slug", "multi", "--add-variant", "67=Bas-Rhin"], monkeypatch)

    add.assert_called_once_with("multi", "67", "Bas-Rhin")
    out = json.loads(capsys.readouterr().out)
    assert out["variants"] == [{"key": "67", "label": "Bas-Rhin", "token": "t"}]


def test_dod_7_remove_variant_by_key(runtime, monkeypatch, mocker, capsys):
    cli = _load("update_dashboard")
    _updated(mocker, cli)
    remove = mocker.patch.object(cli, "remove_variant", return_value=True)
    mocker.patch.object(cli, "list_variants", return_value=[])
    mocker.patch.object(cli, "list_publications", return_value=[])

    _run(cli, ["--slug", "multi", "--remove-variant", "67"], monkeypatch)

    remove.assert_called_once_with("multi", "67")
    assert json.loads(capsys.readouterr().out)["variants"] == []


@pytest.mark.parametrize("bad", ["67", "=Bas-Rhin", "67="], ids=["no-equal", "empty-key", "empty-label"])
def test_dod_7_malformed_add_variant_is_refused(runtime, monkeypatch, mocker, bad):
    cli = _load("update_dashboard")
    mocker.patch.object(cli, "update_dashboard")
    with pytest.raises(SystemExit) as exc:
        _run(cli, ["--slug", "multi", "--add-variant", bad], monkeypatch)
    assert exc.value.code != 0


def test_dod_7_duplicate_key_error_is_reported_with_exit_1(runtime, monkeypatch, mocker, capsys):
    cli = _load("update_dashboard")
    _updated(mocker, cli)
    mocker.patch.object(cli, "list_variants", return_value=[])
    mocker.patch.object(cli, "add_variant", side_effect=ValueError("déclinaison déjà déclarée : 67"))
    with pytest.raises(SystemExit) as exc:
        _run(cli, ["--slug", "multi", "--add-variant", "67=Bas-Rhin"], monkeypatch)
    assert exc.value.code == 1
    assert "déjà déclarée" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("declared", "argv"),
    [
        (
            [{"key": "67", "label": "Bas-Rhin", "token": "t"}],
            ["--add-variant", "68=Haut-Rhin", "--add-variant", "67=Bis"],
        ),
        ([], ["--add-variant", "67=Bas-Rhin", "--add-variant", "67=Bis"]),
    ],
    ids=["already in base", "twice in the arguments"],
)
def test_dod_12_a_duplicate_key_is_refused_before_any_declaration(runtime, monkeypatch, mocker, capsys, declared, argv):
    cli = _load("update_dashboard")
    _updated(mocker, cli)
    mocker.patch.object(cli, "list_variants", return_value=declared)
    add = mocker.patch.object(cli, "add_variant")

    with pytest.raises(SystemExit) as exc:
        _run(cli, ["--slug", "multi", *argv], monkeypatch)

    assert exc.value.code == 1
    assert "déjà déclarée : 67" in capsys.readouterr().err
    add.assert_not_called()


def test_dod_9_create_dashboard_multi_source_flag(runtime, monkeypatch, mocker, capsys):
    cli = _load("create_dashboard")
    dashboard = mocker.Mock(
        slug="multi",
        first_author_email="bob@x",
        created_in_conversation_id="conv-1",
        created_at=datetime.now(timezone.utc),
    )
    create = mocker.patch.object(cli, "create_dashboard", return_value=dashboard)

    _run(cli, ["--slug", "multi", "--title", "T", "--description", "D", "--has-cron", "--multi-source"], monkeypatch)

    assert create.call_args.kwargs["multi_source"] is True
    assert json.loads(capsys.readouterr().out)["slug"] == "multi"


@pytest.mark.parametrize(
    ("publications", "announced", "unbounded"),
    [
        ([{"url": "https://statistiques.inclusion.gouv.fr/dashboards/multi", "refresh_paused_at": None}], True, False),
        (
            [{"url": "https://statistiques.inclusion.gouv.fr/dashboards/multi", "refresh_paused_at": "2026-09-01"}],
            True,
            True,
        ),
        ([], False, False),
    ],
    ids=["published", "published-refresh-paused", "not-published"],
)
def test_dod_7_remove_variant_announces_a_public_link_still_online(
    runtime, monkeypatch, mocker, capsys, publications, announced, unbounded
):
    cli = _load("update_dashboard")
    _updated(mocker, cli)
    mocker.patch.object(cli, "remove_variant", return_value=True)
    mocker.patch.object(cli, "list_variants", return_value=[])
    mocker.patch.object(cli, "list_publications", return_value=publications)

    _run(cli, ["--slug", "multi", "--remove-variant", "67"], monkeypatch)

    captured = capsys.readouterr()
    assert ("reste en ligne jusqu'au prochain rafraîchissement" in captured.err) is announced
    assert ("sans borne" in captured.err) is unbounded
    assert (json.loads(captured.out)["notices"] != []) is announced


def test_dod_12_every_add_variant_pair_is_checked_before_any_is_declared(runtime, monkeypatch, mocker, capsys):
    cli = _load("update_dashboard")
    _updated(mocker, cli)
    mocker.patch.object(cli, "list_variants", return_value=[])
    add = mocker.patch.object(cli, "add_variant")

    with pytest.raises(SystemExit) as exc:
        _run(cli, ["--slug", "multi", "--add-variant", "67=Bas-Rhin", "--add-variant", "Bad Key=X"], monkeypatch)

    assert exc.value.code == 1
    assert "Bad Key" in capsys.readouterr().err
    add.assert_not_called()


@pytest.mark.parametrize(("value", "obfuscate"), [("true", True), ("false", False)])
def test_dod_4_obfuscate_variants_applies_before_the_declarations(runtime, monkeypatch, mocker, value, obfuscate):
    cli = _load("update_dashboard")
    _updated(mocker, cli)
    calls = mocker.Mock()
    calls.obfuscate.return_value = []
    mocker.patch.object(cli, "set_obfuscation", calls.obfuscate)
    mocker.patch.object(cli, "add_variant", calls.add)
    mocker.patch.object(cli, "list_variants", return_value=[])

    _run(cli, ["--slug", "multi", "--obfuscate-variants", value, "--add-variant", "67=Bas-Rhin"], monkeypatch)

    assert calls.mock_calls == [mocker.call.obfuscate("multi", obfuscate), mocker.call.add("multi", "67", "Bas-Rhin")]


def test_dod_4_a_mode_switch_warns_that_the_old_links_stop_working(runtime, monkeypatch, mocker, capsys):
    cli = _load("update_dashboard")
    _updated(mocker, cli)
    mocker.patch.object(cli, "set_obfuscation", return_value=["67", "68"])
    mocker.patch.object(cli, "list_variants", return_value=[{"key": "67"}, {"key": "68"}])
    mocker.patch.object(cli, "list_publications", return_value=[])

    _run(cli, ["--slug", "multi", "--obfuscate-variants", "true"], monkeypatch)

    output = json.loads(capsys.readouterr().out)
    assert output["variants"] == [{"key": "67"}, {"key": "68"}]
    assert output["notices"] == [
        "Jetons changés pour 2 déclinaison(s) : les anciens liens ne fonctionnent plus, leurs fichiers de "
        "données ont suivi."
    ]


def test_dod_4_a_mode_switch_names_each_publication_to_refresh(runtime, monkeypatch, mocker, capsys):
    cli = _load("update_dashboard")
    _updated(mocker, cli)
    mocker.patch.object(cli, "set_obfuscation", return_value=["67"])
    mocker.patch.object(cli, "list_variants", return_value=[{"key": "67"}])
    mocker.patch.object(
        cli,
        "list_publications",
        return_value=[
            {"publication_id": "live01", "url": "https://pub/live01", "refresh_paused_at": None},
            {"publication_id": "paus01", "url": "https://pub/paus01", "refresh_paused_at": "2026-10-01"},
        ],
    )

    _run(cli, ["--slug", "multi", "--obfuscate-variants", "true"], monkeypatch)

    notice = json.loads(capsys.readouterr().out)["notices"][0]
    assert "publish_dashboard refresh --publication-id live01 (https://pub/live01)" in notice
    assert "en pause, donc sans borne : paus01 (https://pub/paus01)" in notice


def test_dod_4_a_failed_mode_switch_is_reported_with_exit_1(runtime, monkeypatch, mocker, capsys):
    cli = _load("update_dashboard")
    _updated(mocker, cli)
    mocker.patch.object(cli, "set_obfuscation", side_effect=ValueError("copie échouée, aucun jeton n'a changé"))
    add = mocker.patch.object(cli, "add_variant")

    with pytest.raises(SystemExit) as exc:
        _run(cli, ["--slug", "multi", "--obfuscate-variants", "true"], monkeypatch)

    assert exc.value.code == 1
    assert "aucun jeton n'a changé" in capsys.readouterr().err
    add.assert_not_called()


@pytest.mark.parametrize(("status", "code"), [("success", 0), ("failure", 1), (None, 1)])
def test_dod_4_publish_dashboard_refresh_reports_the_sync(monkeypatch, mocker, capsys, status, code):
    cli = _load("publish_dashboard")
    refresh = mocker.patch.object(cli.publications, "refresh", return_value=status)
    monkeypatch.setattr("sys.argv", ["x", "refresh", "--publication-id", "live01"])

    assert cli.main() == code

    refresh.assert_called_once_with("live01")
    out, err = capsys.readouterr()
    assert (json.loads(out) == {"refreshed": "live01"}) if code == 0 else ("live01" in err)


def test_list_serializes_every_date_of_a_refreshed_publication(monkeypatch, mocker, capsys):
    cli = _load("publish_dashboard")
    refreshed = datetime(2026, 10, 12, 6, 0, tzinfo=timezone.utc)
    mocker.patch.object(
        cli.publications,
        "list_publications",
        return_value=[
            {"id": 1, "published_at": refreshed, "last_successful_refresh_at": refreshed, "unpublished_at": None}
        ],
    )
    monkeypatch.setattr("sys.argv", ["x", "list", "--slug", "tdb"])

    assert cli.main() == 0
    [row] = json.loads(capsys.readouterr().out)
    assert row["last_successful_refresh_at"] == "2026-10-12T06:00:00+00:00"


def test_show_reads_the_dashboard_state_without_runtime_context_or_update(monkeypatch, mocker, capsys):
    cli = _load("update_dashboard")
    monkeypatch.delenv("AUTOMETA_CONVERSATION_ID", raising=False)
    update = mocker.patch.object(cli, "update_dashboard")
    mocker.patch.object(cli, "store").get_dashboard.return_value = {
        "slug": "tdb",
        "first_author_email": "a@x",
        "cron_enabled": True,
    }
    runs = mocker.patch.object(
        cli, "get_app_runs", return_value=[{"status": "failure", "duration_ms": 12, "output": "x" * 1500 + "Boom"}]
    )
    mocker.patch.object(cli, "list_publications", return_value=[{"publication_id": "pub01"}])
    mocker.patch.object(cli, "list_variants", return_value=[])

    _run(cli, ["--slug", "tdb", "--show"], monkeypatch)

    shown = json.loads(capsys.readouterr().out)
    assert (shown["first_author_email"], shown["cron_enabled"]) == ("a@x", True)
    assert [len(run["output"]) for run in shown["cron_runs"]] == [1000]
    assert shown["cron_runs"][0]["output"].endswith("Boom")
    assert shown["publications"] == [{"publication_id": "pub01"}]
    runs.assert_called_once_with("tdb", 5)
    update.assert_not_called()


def test_show_of_an_unknown_dashboard_exits_1(monkeypatch, mocker, capsys):
    cli = _load("update_dashboard")
    mocker.patch.object(cli, "store").get_dashboard.return_value = None

    with pytest.raises(SystemExit) as exc:
        _run(cli, ["--slug", "nope", "--show"], monkeypatch)

    assert exc.value.code == 1
    assert "nope" in capsys.readouterr().err


@pytest.mark.parametrize(
    "change",
    [["--archive"], ["--has-cron", "false"], ["--obfuscate-variants", "false"], ["--set-tags", ""]],
    ids=["archive", "cron off", "plain tokens", "no tags"],
)
def test_show_refuses_to_be_combined_with_a_change(monkeypatch, mocker, capsys, change):
    cli = _load("update_dashboard")
    update = mocker.patch.object(cli, "update_dashboard")
    mocker.patch.object(cli, "store")

    with pytest.raises(SystemExit) as exc:
        _run(cli, ["--slug", "tdb", "--show", *change], monkeypatch)

    assert exc.value.code == 2
    update.assert_not_called()
