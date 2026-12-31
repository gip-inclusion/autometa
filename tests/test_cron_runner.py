"""Robustesse du runner cron face aux pannes : S3, exceptions imprévues, sorties tronquées."""

import ast
import importlib.util
import json
import logging
import os
import subprocess
import sys
import textwrap
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from botocore.exceptions import ClientError
from sqlalchemy.exc import OperationalError

from web import cron

S3_DOWN = ClientError({"Error": {"Code": "ServiceUnavailable", "Message": "x"}}, "ListObjectsV2")


@pytest.fixture(autouse=True)
def no_run_markers(mocker):
    """Couloir unit : les marqueurs `running` du lot et des tâches ne touchent pas la base."""
    mocker.patch.object(cron, "open_batch_run", return_value=None)
    mocker.patch.object(cron, "open_run", return_value=None)
    mocker.patch.object(cron, "last_success_durations", return_value={})


def make_task(slug, **overrides):
    return {
        "slug": slug,
        "title": slug,
        "tier": "app",
        "source": "s3",
        "path": slug,
        "cron_path": f"{slug}/cron.py",
        "enabled": True,
        # Why: large, un runner de CI chargé met parfois plus de cinq secondes à démarrer Python.
        "timeout": 60,
        "schedule": "daily",
        "batch": "maintenance",
        **overrides,
    }


def test_a_system_task_without_a_declared_batch_fails_discovery(tmp_path):
    (tmp_path / "sans-batch").mkdir()
    (tmp_path / "sans-batch" / "cron.py").write_text("print('x')")
    (tmp_path / "sans-batch" / "CRON.md").write_text("---\ntitle: Sans batch\n---\n")

    with pytest.raises(ValueError, match="sans-batch"):
        cron.discover_from_dir(tmp_path, "CRON.md", "system")


def test_dashboards_land_in_the_dashboard_batch(mocker):
    mocker.patch.object(cron.config, "S3_BUCKET", "bucket")
    session = mocker.MagicMock()
    session.execute.return_value.all.return_value = [("tdb1", "T1", True, 300, "0 6 * * *")]
    mocker.patch.object(cron, "get_db").return_value.__enter__.return_value = session
    mocker.patch.object(cron.s3.interactive, "list_files", return_value=[{"path": "tdb1/cron.py"}])

    assert [task["batch"] for task in cron.discover_from_s3()] == [cron.DASHBOARD_BATCH]


def test_discover_from_s3_fails_loudly_when_the_listing_fails(mocker):
    mocker.patch.object(cron.config, "S3_BUCKET", "bucket")
    session = mocker.MagicMock()
    session.execute.return_value.all.return_value = [("tdb1", "T1", True, 300, "0 6 * * *")]
    mocker.patch.object(cron, "get_db").return_value.__enter__.return_value = session
    mocker.patch.object(cron.s3._client, "get_paginator").return_value.paginate.side_effect = S3_DOWN

    with pytest.raises(ClientError):
        cron.discover_from_s3()


@pytest.mark.parametrize("error", [RuntimeError("bug"), S3_DOWN])
def test_run_all_runs_every_task_and_records_a_failure_when_one_raises(mocker, error):
    mocker.patch.object(cron, "discover_cron_tasks", return_value=[make_task("a"), make_task("b"), make_task("c")])
    mocker.patch.object(cron, "last_verdict", return_value=None)
    mocker.patch.object(cron, "notify_cron_status_change")
    record_run = mocker.patch.object(cron, "record_run")
    prepare = mocker.patch.object(cron, "prepare_s3_workdir", side_effect=error)

    results = cron.run_all(batch="maintenance")

    assert prepare.call_count == 3
    assert [r["status"] for r in results] == ["failure"] * 3
    assert [c.args[0]["slug"] for c in record_run.call_args_list] == ["a", "b", "c"]


def test_execute_task_reports_a_failure_when_it_raises(mocker):
    mocker.patch.object(cron, "prepare_s3_workdir", side_effect=RuntimeError("bug"))
    mocker.patch.object(cron, "record_run")

    result = cron.execute_task(make_task("a"), trigger="manual")

    assert result["status"] == "failure"


def test_execute_task_records_success_when_the_publication_refresh_fails(mocker, tmp_path):
    (tmp_path / "cron.py").write_text("print('ok')")
    mocker.patch.object(cron, "prepare_s3_workdir", return_value=(tmp_path, {}))
    mocker.patch.object(cron, "upload_s3_results")
    mocker.patch.object(cron.publications, "exposure_problems", return_value=[])
    mocker.patch.object(cron.publications, "refresh", side_effect=OperationalError("stmt", {}, Exception("db")))
    record_run = mocker.patch.object(cron, "record_run")
    task = make_task("tdb-pub1", source="s3-publication", dashboard_slug="tdb", publication_id="pub1")

    result = cron.execute_task(task, trigger="manual")

    assert result["status"] == "success"
    assert record_run.call_args.args[0]["status"] == "success"


@pytest.mark.parametrize(("source", "repeat"), [("s3", False), ("s3-publication", True)])
def test_execute_task_repeats_failure_alerts_only_for_publications(mocker, tmp_path, source, repeat):
    (tmp_path / "cron.py").write_text("import sys; sys.exit(1)")
    mocker.patch.object(cron, "prepare_s3_workdir", return_value=(tmp_path, {}))
    mocker.patch.object(cron, "last_verdict", return_value=None)
    mocker.patch.object(cron, "record_run")
    notify = mocker.patch.object(cron, "notify_cron_status_change")
    task = make_task("tdb-pub1", source=source, dashboard_slug="tdb", publication_id="pub1")

    cron.execute_task(task)

    assert notify.call_args.kwargs["repeat"] is repeat


def test_combine_output_keeps_the_stderr_tail_when_stdout_is_huge():
    output = cron.combine_output("x" * cron.MAX_OUTPUT_SIZE, "noise\n" * 10_000 + "Traceback: boom")

    assert output.endswith("Traceback: boom")
    assert len(output) <= cron.MAX_OUTPUT_SIZE


def test_execute_task_alerts_slack_with_stderr_rather_than_stdout(mocker, tmp_path):
    mocker.patch.object(cron, "last_verdict", return_value=None)
    mocker.patch.object(cron, "record_run")
    notify = mocker.patch.object(cron, "notify_cron_status_change")
    task = write_task(
        tmp_path,
        """
        import sys
        print("x" * 60_000)
        print("Traceback: boom", file=sys.stderr)
        sys.exit(1)
        """,
    )

    result = cron.execute_task(task)

    assert "Traceback: boom" in result["output"]
    assert notify.call_args.args[3] == "Traceback: boom"


def run_dashboard_script(mocker, tmp_path, body, *, batch=cron.DASHBOARD_BATCH):
    """Exécute un vrai cron.py comme un TDB : S3 remplacé par le dossier, aucun upload."""
    workdir = tmp_path / "cron-tdb"
    workdir.mkdir()
    (workdir / "cron.py").write_text(textwrap.dedent(body))
    mocker.patch.object(cron, "last_verdict", return_value=None)
    mocker.patch.object(cron, "open_run", return_value=None)
    mocker.patch.object(cron, "record_run")
    mocker.patch.object(cron, "notify_cron_status_change")
    mocker.patch.object(cron, "log_facade_violations")
    mocker.patch.object(cron, "prepare_s3_workdir", return_value=(workdir, {}))
    upload = mocker.patch.object(cron, "upload_s3_results")
    result = cron.execute_task(make_task("tdb", batch=batch, timeout=60))
    return result, upload, tmp_path


FAILING_QUERY = """
    from lib.dashboard_api import query_metabase

    result = query_metabase("instance-inconnue", sql="SELECT 1")
    print("le script continue", result.success)
"""


def test_a_script_that_survives_a_failed_query_is_degraded_and_keeps_its_files(mocker, tmp_path):
    result, upload, folder = run_dashboard_script(mocker, tmp_path, FAILING_QUERY)

    assert (result["status"], result["failed_queries"]) == ("degraded", 1)
    assert "1 requête(s) en échec" in result["output"]
    upload.assert_called_once()
    assert not list(folder.glob("*.query-failures"))


def test_a_script_without_failed_query_stays_a_success(mocker, tmp_path):
    result, _, _ = run_dashboard_script(mocker, tmp_path, "print('ok')")

    assert (result["status"], result["failed_queries"]) == ("success", 0)


@pytest.mark.parametrize(
    ("returncode", "expected"),
    [(0, "degraded"), (cron.PARTIAL_EXIT_CODE, "failure"), (1, "failure"), (None, "timeout")],
)
def test_a_failed_query_only_softens_a_run_that_exited_cleanly(mocker, tmp_path, returncode, expected):
    def run(command, cwd, env, timeout, slug):
        Path(env["AUTOMETA_QUERY_FAILURES_FILE"]).write_text("HTTP 500\n")
        return returncode, "", ""

    mocker.patch.object(cron, "run_task_process", side_effect=run)

    result, _, _ = run_dashboard_script(mocker, tmp_path, "print('non exécuté')")

    assert result["status"] == expected


def test_a_system_task_is_never_watched_for_failed_queries(mocker, tmp_path):
    mocker.patch.object(cron, "last_verdict", return_value=None)
    mocker.patch.object(cron, "record_run")
    mocker.patch.object(cron, "notify_cron_status_change")
    task = write_task(
        tmp_path,
        """
        import os
        print(os.environ.get("AUTOMETA_QUERY_FAILURES_FILE", "absent"))
        """,
    )

    result = cron.execute_task(task)

    assert (result["status"], result["output"].strip()) == ("success", "absent")


def test_the_failures_file_never_outlives_its_run_nor_reaches_the_workdir(mocker, tmp_path):
    seen = {}

    def run(command, cwd, env, timeout, slug):
        seen["path"] = Path(env["AUTOMETA_QUERY_FAILURES_FILE"])
        seen["path"].write_text("HTTP 500\n")
        seen["cwd"] = Path(cwd)
        return 0, "", ""

    mocker.patch.object(cron, "run_task_process", side_effect=run)

    run_dashboard_script(mocker, tmp_path, "print('non exécuté')")

    assert not seen["path"].is_relative_to(seen["cwd"])
    assert not seen["path"].exists()


@pytest.mark.parametrize(
    ("status", "previous", "expected"),
    [
        ("degraded", "failure", None),
        ("degraded", "success", None),
        ("success", "failure", "rétabli"),
        ("failure", "success", "en échec"),
    ],
)
def test_a_degraded_run_neither_opens_nor_closes_a_red_alert(mocker, status, previous, expected):
    notify = mocker.patch.object(cron.alerts, "notify_alert_channel")

    cron.notify_cron_status_change("tdb", status, previous, "erreur")

    assert (expected in notify.call_args.args[0]) if expected else not notify.called


def test_cron_alert_snippet_shows_the_end_of_a_long_error(mocker):
    notify = mocker.patch.object(cron.alerts, "notify_alert_channel")

    cron.notify_cron_status_change("my-app", "failure", "success", "frame\n" * 500 + "ValueError: boom")

    assert "ValueError: boom" in notify.call_args.args[0]


def write_task(tmp_path, body, **overrides):
    script = tmp_path / "cron.py"
    script.write_text(textwrap.dedent(body))
    return make_task("sys", source=None, tier="system", path=str(tmp_path), cron_path=str(script), **overrides)


def run_task_offline(mocker, task, **kwargs):
    mocker.patch.object(cron, "record_run")
    return cron.execute_task(task, trigger="manual", **kwargs)


def test_execute_task_logs_each_line_of_the_task_output(mocker, tmp_path, caplog):
    task = write_task(
        tmp_path,
        """
        import sys
        print("ligne stdout")
        print("ligne stderr", file=sys.stderr)
        """,
    )

    with caplog.at_level(logging.INFO, logger="web.cron"):
        result = run_task_offline(mocker, task)

    logged = {r.getMessage(): getattr(r, "cron.task.stream", None) for r in caplog.records}
    assert logged.get("ligne stdout") == "stdout"
    assert logged.get("ligne stderr") == "stderr"
    assert result["status"] == "success"


@pytest.mark.parametrize(
    ("printed", "logged"),
    [
        ("contact: prenom.nom@inclusion.gouv.fr", "contact: ***"),
        ("DETAIL:  Failing row contains (42, Dupont, null).", "DETAIL:  Failing row contains ***."),
        ("12 lignes synchronisées", "12 lignes synchronisées"),
    ],
)
def test_execute_task_masks_values_before_logging_them(mocker, tmp_path, caplog, printed, logged):
    task = write_task(tmp_path, f"print({printed!r})")

    with caplog.at_level(logging.INFO, logger="web.cron"):
        result = run_task_offline(mocker, task)

    assert logged in [r.getMessage() for r in caplog.records]
    assert printed in result["output"]


def test_execute_task_logs_progress_before_a_timeout_kills_the_task(mocker, tmp_path, caplog):
    task = write_task(
        tmp_path,
        """
        import sys, time
        print("avant le blocage", flush=True)
        time.sleep(30)
        """,
        timeout=1,
    )

    with caplog.at_level(logging.INFO, logger="web.cron"):
        result = run_task_offline(mocker, task)

    assert result["status"] == "timeout"
    assert result["duration_ms"] < 10_000
    assert "avant le blocage" in [r.getMessage() for r in caplog.records]


def test_execute_task_still_stores_both_streams_in_the_run(mocker, tmp_path):
    task = write_task(
        tmp_path,
        """
        import sys
        print("sortie normale")
        print("erreur fatale", file=sys.stderr)
        sys.exit(1)
        """,
    )

    result = run_task_offline(mocker, task)

    assert result["status"] == "failure"
    assert "sortie normale" in result["output"]
    assert "erreur fatale" in result["output"]


def env_for_subprocess():
    # Why: transmission de l'environnement complet au sous-processus, pas une lecture de configuration.
    return dict(os.environ)  # noqa: TID251


def repo_system_tasks():
    return cron.discover_from_dir(cron.config.CRON_DIR, "CRON.md", "system")


def scheduled_batch(command: str) -> str:
    """Le lot d'une ligne de cron.json : la valeur qui suit --batch, jamais le dernier mot brut
    — un --budget en fin de ligne le déplacerait silencieusement."""
    tokens = command.split()
    return tokens[tokens.index("--batch") + 1] if "--batch" in tokens else tokens[-1]


def test_sync_webinaires_is_a_runner_task_so_its_runs_are_recorded():
    assert "sync-webinaires" in {task["slug"] for task in repo_system_tasks()}


def test_no_scalingo_job_schedules_a_task_the_runner_already_owns():
    # Why: le test suppose la convention de cron.json — chaque job passe --batch, jamais le slug
    # nu d'une tâche déjà possédée par le runner.
    jobs = json.loads((Path(cron.config.BASE_DIR) / "cron.json").read_text())["jobs"]
    owned = {task["slug"] for task in repo_system_tasks()}

    assert [job["command"] for job in jobs if scheduled_batch(job["command"]) in owned] == []


PROBE_RUNNER = """
    import os, sys

    from web.cron import run_task_process

    returncode, stdout, _ = run_task_process(
        [sys.executable, sys.argv[1]], sys.argv[2], dict(os.environ), int(sys.argv[3]), "probe"
    )
    print(f"RESULT {returncode} {stdout.strip()}")
    """


def probe_run_task_process(tmp_path, body, timeout):
    """run_task_process joué dans un interpréteur jetable : un gel de la fonction comme un gel de la
    sortie de l'interpréteur se voient alors comme un dépassement de délai, pas comme un test suspendu."""
    (tmp_path / "cron.py").write_text(textwrap.dedent(body))
    (tmp_path / "runner.py").write_text(textwrap.dedent(PROBE_RUNNER))
    return subprocess.run(
        [sys.executable, str(tmp_path / "runner.py"), str(tmp_path / "cron.py"), str(tmp_path), str(timeout)],
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
        env={**env_for_subprocess(), "PYTHONPATH": str(cron.config.BASE_DIR)},
    )


@pytest.mark.parametrize(
    ("body", "timeout", "expected"),
    [
        (
            """
            import subprocess
            subprocess.Popen(['sleep', '40'])
            print('go', flush=True)
            """,
            30,
            "RESULT 0 go",
        ),
        (
            """
            import subprocess, sys, time
            subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(40)'], start_new_session=True)
            print('go', flush=True)
            time.sleep(40)
            """,
            1,
            "RESULT None",
        ),
    ],
    ids=["succes_avec_processus_de_fond", "timeout_avec_descendant_echappe"],
)
def test_run_task_process_never_holds_the_container(tmp_path, body, timeout, expected):
    # Why: deux gels distincts se referment ici. Une tâche qui réussit bien avant son timeout mais
    # laisse un processus d'arrière-plan tenant les tuyaux bloquait `run_task_process` sans fin ; et
    # des threads de drainage non daemon retenaient la sortie de l'interpréteur même après son retour.
    completed = probe_run_task_process(tmp_path, body, timeout)

    assert expected in completed.stdout, completed.stderr


def test_a_task_never_receives_the_scalingo_token(mocker, monkeypatch, tmp_path):
    # Why: le jeton Scalingo autorise `POST /v1/apps/<app>/run`, donc l'exécution de commandes
    # arbitraires sur la production. Les cron.py de tableaux de bord sont écrits par l'agent et
    # stockés sur S3 : aucun diff ne les relit, ils ne doivent jamais le voir passer.
    monkeypatch.setenv("SCALINGO_API_TOKEN", "tk-secret")
    monkeypatch.setenv("CRON_TEMOIN", "transmis")
    task = write_task(
        tmp_path,
        """
        import os
        print(os.environ.get("SCALINGO_API_TOKEN", "absent"))
        print(os.environ.get("CRON_TEMOIN", "perdu"))
        """,
    )

    result = run_task_offline(mocker, task)

    assert "absent" in result["output"]
    assert "tk-secret" not in result["output"]
    assert "transmis" in result["output"]


def test_a_successful_task_takes_its_background_processes_down_with_it(tmp_path):
    # Why: voulu — un processus de fond survivant tiendrait les tuyaux, et le conteneur avec eux.
    # Une tâche n'a rien à laisser tourner après son retour, succès compris.
    pid_file = tmp_path / "child.pid"
    (tmp_path / "cron.py").write_text(
        textwrap.dedent(
            f"""
            import subprocess
            child = subprocess.Popen(['sleep', '40'])
            open({str(pid_file)!r}, 'w').write(str(child.pid))
            """
        )
    )

    returncode, _, _ = cron.run_task_process(
        [sys.executable, str(tmp_path / "cron.py")], str(tmp_path), env_for_subprocess(), 30, "sys"
    )

    assert returncode == 0
    assert not process_alive(int(pid_file.read_text()))


def process_alive(pid):
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        time.sleep(0.1)
    return True


def test_every_batch_starts_at_the_hour_cron_json_says():
    # Why: BATCH_START n'est vrai que tant qu'il recopie cron.json — sinon une tâche manquée se
    # compterait depuis une heure où plus rien ne tourne.
    jobs = json.loads((Path(cron.config.BASE_DIR) / "cron.json").read_text())["jobs"]
    scheduled = {
        scheduled_batch(job["command"]): (int(job["command"].split()[1]), int(job["command"].split()[0]))
        for job in jobs
    }

    assert cron.BATCH_START == scheduled


def test_every_batch_has_the_container_size_cron_json_says():
    jobs = json.loads((Path(cron.config.BASE_DIR) / "cron.json").read_text())["jobs"]

    assert cron.BATCH_SIZE == {scheduled_batch(job["command"]): job.get("size", "M") for job in jobs}


UTC = timezone.utc


@pytest.mark.parametrize(
    ("schedule", "batch", "now", "expected"),
    [
        ("daily", "synchros", datetime(2026, 9, 29, 2, 5, tzinfo=UTC), True),
        ("weekly", "tableaux", datetime(2026, 9, 28, 6, 5, tzinfo=UTC), True),
        ("weekly", "tableaux", datetime(2026, 9, 29, 6, 5, tzinfo=UTC), False),
        # Why: dimanche 23:30 UTC, c'est déjà lundi à Paris — le lot de dimanche ne doit rien y voir.
        ("weekly", "synchros", datetime(2026, 9, 27, 23, 30, tzinfo=UTC), False),
        # Why: un lot parti lundi et qui déborde après minuit reste le lot du lundi.
        ("weekly", "tableaux", datetime(2026, 9, 29, 0, 30, tzinfo=UTC), True),
        ("monthly", "tableaux", datetime(2026, 10, 1, 6, 10, tzinfo=UTC), True),
        ("monthly", "tableaux", datetime(2026, 10, 2, 0, 30, tzinfo=UTC), True),
        ("monthly", "synchros", datetime(2026, 9, 30, 23, 0, tzinfo=UTC), False),
    ],
)
def test_a_task_is_due_on_the_utc_day_its_batch_started(mocker, schedule, batch, now, expected):
    mocker.patch.object(cron, "utcnow", return_value=now)

    assert cron.is_due(schedule, batch) is expected


@pytest.mark.parametrize(
    ("schedule", "batch", "now", "expected"),
    [
        ("daily", "synchros", datetime(2026, 9, 28, 1, 0, tzinfo=UTC), datetime(2026, 9, 28, 2, 0, tzinfo=UTC)),
        ("daily", "synchros", datetime(2026, 9, 28, 2, 0, tzinfo=UTC), datetime(2026, 9, 29, 2, 0, tzinfo=UTC)),
        ("daily", "tableaux", datetime(2026, 9, 28, 3, 0, tzinfo=UTC), datetime(2026, 9, 28, 6, 0, tzinfo=UTC)),
        ("weekly", "synchros", datetime(2026, 9, 28, 3, 0, tzinfo=UTC), datetime(2026, 10, 5, 2, 0, tzinfo=UTC)),
        ("monthly", "synchros", datetime(2026, 12, 15, 3, 0, tzinfo=UTC), datetime(2027, 1, 1, 2, 0, tzinfo=UTC)),
    ],
)
def test_the_next_run_starts_at_the_utc_hour_of_the_task_batch(schedule, batch, now, expected):
    assert cron.next_cron_run(schedule, batch, now=now) == expected


def test_a_task_emitting_non_utf8_bytes_does_not_derail_the_run(mocker, tmp_path):
    task = write_task(
        tmp_path,
        """
        import sys
        sys.stdout.buffer.write(b"octets \\xff\\xfe bruts\\n")
        sys.stdout.flush()
        """,
    )

    result = run_task_offline(mocker, task)

    assert result["status"] == "success"
    assert "bruts" in result["output"]


@pytest.mark.parametrize(
    "error", [ClientError({"Error": {"Code": "X", "Message": "m" * 80_000}}, "Op"), RuntimeError("m" * 80_000)]
)
def test_an_enormous_exception_message_is_truncated_before_reaching_the_database(mocker, error):
    mocker.patch.object(cron, "discover_cron_tasks", return_value=[make_task("a")])
    mocker.patch.object(cron, "last_verdict", return_value=None)
    mocker.patch.object(cron, "notify_cron_status_change")
    mocker.patch.object(cron, "prepare_s3_workdir", side_effect=error)
    record_run = mocker.patch.object(cron, "record_run")

    cron.run_all(batch="maintenance")

    assert len(record_run.call_args.args[0]["output"]) <= cron.MAX_OUTPUT_SIZE


def test_the_run_keeps_the_end_of_both_streams(mocker, tmp_path):
    task = write_task(
        tmp_path,
        """
        import sys
        for i in range(5_000):
            print(f"bavardage numero {i:05d}")
        print("DERNIERE LIGNE STDOUT")
        for i in range(2_000):
            print(f"bruit numero {i:05d}", file=sys.stderr)
        print("DERNIERE LIGNE STDERR", file=sys.stderr)
        """,
    )

    result = run_task_offline(mocker, task)

    assert "DERNIERE LIGNE STDOUT" in result["output"]
    assert "DERNIERE LIGNE STDERR" in result["output"]


def test_combine_output_never_exceeds_the_budget_whatever_the_budget(mocker):
    mocker.patch.object(cron, "MAX_OUTPUT_SIZE", 20)

    assert len(cron.combine_output("s" * 500, "e" * 500)) <= 20


def test_a_task_that_floods_its_output_does_not_flood_the_logs(mocker, tmp_path, caplog):
    mocker.patch.object(cron, "MAX_LOGGED_LINES", 50)
    task = write_task(
        tmp_path,
        """
        for i in range(400):
            print(f"ligne {i}")
        """,
    )

    with caplog.at_level(logging.INFO, logger="web.cron"):
        run_task_offline(mocker, task)

    streamed = [r for r in caplog.records if getattr(r, "cron.task.stream", None) == "stdout"]
    assert len(streamed) <= 51
    assert any("350" in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)


def test_a_manual_run_that_raises_still_records_a_failed_run(mocker):
    mocker.patch.object(cron, "discover_cron_tasks", return_value=[make_task("a")])
    mocker.patch.object(cron, "execute_task", side_effect=RuntimeError("bug"))
    record_run = mocker.patch.object(cron, "record_run")

    [result] = cron.run_task_and_publications("a", trigger="manual")

    assert result["status"] == "failure"
    assert record_run.call_args.args[0]["slug"] == "a"


def test_a_manual_run_records_a_failure_when_the_discovery_cannot_reach_s3(mocker):
    # Why: la découverte liste S3 ; hors de tout try, une secousse faisait exploser le conteneur
    # avec une traceback et aucune ligne en base — l'utilisateur n'aurait jamais rien vu revenir.
    mocker.patch.object(cron, "discover_cron_tasks", side_effect=S3_DOWN)
    record_run = mocker.patch.object(cron, "record_run")

    [result] = cron.run_task_and_publications("tdb1", "manual")

    assert result["status"] == "failure"
    assert record_run.call_args.args[0]["slug"] == "tdb1"


def publication(dashboard_slug, publication_id):
    return make_task(
        f"{dashboard_slug}-{publication_id}",
        source="s3-publication",
        tier="publication",
        dashboard_slug=dashboard_slug,
        publication_id=publication_id,
    )


def executed_slugs(mocker, discovered, slug):
    discover = mocker.patch.object(cron, "discover_cron_tasks", return_value=discovered)
    execute = mocker.patch.object(
        cron, "execute_task", side_effect=lambda task, trigger: {"slug": task["slug"], "status": "success"}
    )
    results = cron.run_task_and_publications(slug)
    assert [r["slug"] for r in results] == [call.args[0]["slug"] for call in execute.call_args_list]
    return [r["slug"] for r in results], discover.call_count


def test_a_manual_run_of_a_dashboard_refreshes_its_publications_from_a_single_discovery(mocker):
    discovered = [make_task("tdb1"), publication("tdb1", "pub1"), publication("tdb2", "pub9")]

    slugs, discoveries = executed_slugs(mocker, discovered, "tdb1")

    assert slugs == ["tdb1", "tdb1-pub1"]
    assert discoveries == 1


@pytest.mark.parametrize(
    ("discovered", "slug"),
    [
        ([make_task("sys", source=None), publication("sys", "pub1")], "sys"),
        ([publication("tdb1", "pub1")], "tdb1-pub1"),
    ],
    ids=["tache_systeme", "publication"],
)
def test_only_a_dashboard_brings_its_publications_along(mocker, discovered, slug):
    assert executed_slugs(mocker, discovered, slug) == ([slug], 1)


def test_an_unknown_slug_still_returns_one_failing_result(mocker):
    mocker.patch.object(cron, "discover_cron_tasks", return_value=[])
    execute = mocker.patch.object(cron, "execute_task")

    results = cron.run_task_and_publications("ghost")

    assert [(r["slug"], r["status"]) for r in results] == [("ghost", "failure")]
    execute.assert_not_called()


def test_system_tasks_still_run_when_the_database_is_unreachable(mocker, tmp_path):
    # Why: en production S3_BUCKET est renseigné, donc discover_from_s3 ouvre la base et lève. Un
    # test qui vide S3_BUCKET n'exerce que les court-circuits et promet une résilience absente.
    (tmp_path / "sys-task").mkdir()
    (tmp_path / "sys-task" / "cron.py").write_text("print('hello')")
    (tmp_path / "sys-task" / "CRON.md").write_text("---\nbatch: maintenance\n---\n")
    mocker.patch.object(cron.config, "CRON_DIR", tmp_path)
    mocker.patch.object(cron.config, "S3_BUCKET", "bucket")
    mocker.patch.object(cron, "get_db", side_effect=OperationalError("stmt", {}, Exception("db down")))
    mocker.patch.object(cron.alerts, "notify_alert_channel")
    execute = mocker.patch.object(
        cron, "execute_task", return_value={"slug": "sys-task", "status": "success", "duration_ms": 1, "output": ""}
    )

    results = cron.run_all(batch="maintenance")

    assert len(results) == 1
    assert execute.call_args.args[0]["slug"] == "sys-task"


def test_a_workdir_that_survives_its_removal_is_reported(mocker, tmp_path, caplog):
    mocker.patch.object(cron.shutil, "rmtree")

    with caplog.at_level(logging.WARNING, logger="web.cron"):
        cron.remove_workdir(tmp_path)

    assert caplog.records


def test_an_s3_outage_still_runs_the_system_tasks_without_alerting(mocker):
    mocker.patch.object(cron, "discover_cron_tasks", side_effect=S3_DOWN)
    mocker.patch.object(cron, "discover_system_tasks", return_value=[make_task("sys", source=None, tier="system")])
    execute = mocker.patch.object(
        cron, "execute_task", return_value={"slug": "sys", "status": "success", "duration_ms": 1}
    )
    notify = mocker.patch.object(cron.alerts, "notify_alert_channel")

    results = cron.run_all(batch="maintenance")

    assert [r["slug"] for r in results] == ["sys"]
    assert execute.call_count == 1
    notify.assert_not_called()


def test_an_s3_outage_alerts_once_from_the_dashboard_batch_which_runs_nothing(mocker):
    # Why: les quatre conteneurs découvrent en même temps ; seul le lot des tableaux de bord perd
    # tout, c'est donc lui seul qui parle — et il ne prétend pas faire tourner des tâches système.
    mocker.patch.object(cron, "discover_cron_tasks", side_effect=S3_DOWN)
    mocker.patch.object(cron, "discover_system_tasks", return_value=[make_task("sys", source=None, tier="system")])
    execute = mocker.patch.object(cron, "execute_task")
    notify = mocker.patch.object(cron.alerts, "notify_alert_channel")

    cron.run_all(batch=cron.DASHBOARD_BATCH)

    execute.assert_not_called()
    notify.assert_called_once()
    assert f"`{cron.DASHBOARD_BATCH}`" in notify.call_args.args[0]
    assert "système" not in notify.call_args.args[0]


def test_a_batch_over_its_budget_stops_launching_and_says_which_tasks_it_dropped(mocker):
    tasks = [make_task("a", source=None), make_task("b", source=None), make_task("c", source=None)]
    mocker.patch.object(cron, "discover_cron_tasks", return_value=tasks)
    mocker.patch.object(cron, "is_due", return_value=True)
    # Why: un compte d'appels exact rendrait ce test coupleé au nombre de lignes de run_all qui
    # lisent l'horloge. On exprime plutôt le scénario : le budget n'est dépassé qu'une fois que la
    # première tâche a effectivement tourné, quel que soit le nombre d'appels à monotonic() avant.
    budget_consumed = False

    def fake_monotonic():
        return 99 if budget_consumed else 0

    def fake_execute_task(task, trigger, batch_run_id):
        nonlocal budget_consumed
        budget_consumed = True
        return {"slug": "a", "status": "success", "duration_ms": 1, "output": ""}

    mocker.patch.object(cron.time, "monotonic", side_effect=fake_monotonic)
    execute = mocker.patch.object(cron, "execute_task", side_effect=fake_execute_task)
    record_run = mocker.patch.object(cron, "record_run")
    notify = mocker.patch.object(cron.alerts, "notify_alert_channel")

    cron.run_all(batch="maintenance", budget=10)

    assert execute.call_count == 1
    assert [call.args[0]["slug"] for call in record_run.call_args_list] == ["b", "c"]
    assert {call.args[0]["status"] for call in record_run.call_args_list} == {"skipped"}
    notify.assert_called_once()


def test_next_cron_run_counts_in_utc_like_the_scalingo_schedule(mocker):
    mocker.patch.object(cron, "utcnow", return_value=datetime(2026, 7, 1, 5, 0, tzinfo=timezone.utc))
    assert cron.next_cron_run("daily", cron.DASHBOARD_BATCH) == datetime(2026, 7, 1, 6, 0, tzinfo=timezone.utc)


def test_a_batch_without_a_budget_runs_everything(mocker):
    tasks = [make_task("a", source=None), make_task("b", source=None)]
    mocker.patch.object(cron, "discover_cron_tasks", return_value=tasks)
    mocker.patch.object(cron, "is_due", return_value=True)
    execute = mocker.patch.object(
        cron, "execute_task", return_value={"slug": "x", "status": "success", "duration_ms": 1, "output": ""}
    )

    cron.run_all(batch="maintenance")

    assert execute.call_count == 2


def test_the_cron_entry_point_counts_degraded_runs_apart(monkeypatch, mocker, capsys):
    monkeypatch.setattr("sys.argv", ["cron", "--batch", "maintenance"])
    mocker.patch.object(cron, "setup_logging")
    results = [{"status": status} for status in ("success", "degraded", "failure")]
    mocker.patch.object(cron, "run_all", return_value=results)

    cron.main()

    assert "Done: 1 succeeded, 1 degraded, 1 failed" in capsys.readouterr().out


def test_the_cron_entry_point_does_not_report_to_sentry(monkeypatch, mocker):
    monkeypatch.setattr("sys.argv", ["cron", "--batch", "maintenance"])
    mocker.patch.object(cron, "setup_logging")
    mocker.patch.object(cron, "run_all", return_value=[])
    init = mocker.patch("sentry_sdk.init")

    cron.main()

    init.assert_not_called()


@pytest.mark.parametrize("option", ["--budget", "--workers"])
@pytest.mark.parametrize("value", ["0", "-5"])
def test_the_cron_entry_point_refuses_a_budget_or_workers_that_is_not_positive(
    monkeypatch, mocker, capsys, option, value
):
    monkeypatch.setattr("sys.argv", ["cron", "--batch", "tableaux", option, value])
    mocker.patch.object(cron, "setup_logging")
    run_all = mocker.patch.object(cron, "run_all")

    with pytest.raises(SystemExit) as exc_info:
        cron.main()

    assert exc_info.value.code != 0
    assert option in capsys.readouterr().err
    run_all.assert_not_called()


def test_the_cron_entry_point_refuses_to_run_with_no_mode_and_no_batch(monkeypatch, mocker, capsys):
    monkeypatch.setattr("sys.argv", ["cron"])
    mocker.patch.object(cron, "setup_logging")

    with pytest.raises(SystemExit) as exc_info:
        cron.main()

    assert exc_info.value.code != 0
    assert "batch" in capsys.readouterr().err.lower()


@pytest.mark.parametrize(
    ("argv", "mocked"),
    [
        (["cron", "--list"], "discover_cron_tasks"),
        (["cron", "--app", "sys-task"], "run_task_and_publications"),
        (["cron", "--facade-audit"], "facade_audit"),
    ],
)
def test_a_mode_runs_without_a_batch(monkeypatch, mocker, argv, mocked):
    monkeypatch.setattr("sys.argv", argv)
    mocker.patch.object(cron, "setup_logging")
    mocker.patch.object(cron, "discover_cron_tasks", return_value=[])
    mocker.patch.object(cron, "facade_audit", return_value=[])
    mocker.patch.object(
        cron,
        "run_task_and_publications",
        return_value=[{"slug": "sys-task", "status": "success", "duration_ms": 1, "output": ""}],
    )

    cron.main()

    assert getattr(cron, mocked).called


@pytest.mark.parametrize("slug", ["sync-sites", "sync-inventory", "sync-webinaires", "sync-connectors", "sync-tags"])
def test_every_copy_of_an_external_source_runs_in_the_synchros_batch(slug):
    # Why: le lot suit la nature du travail — les synchros tournent à 02:00, avant les tableaux de
    # bord qu'elles alimentent, et à l'écart de la fenêtre de 06:00.
    tasks = {task["slug"]: task for task in repo_system_tasks()}

    assert tasks[slug]["batch"] == "synchros"


def test_declared_batches_and_scheduled_batches_are_the_same_set():
    # Why: dans un sens, une faute de frappe dans `batch:` donne une tâche découverte, activée, due
    # — et jamais exécutée. Dans l'autre, une faute de frappe dans cron.json démarre chaque jour un
    # conteneur qui ne trouve aucune tâche, imprime « 0 succeeded, 0 failed » et sort en 0. Le lot
    # des tableaux de bord n'est déclaré par aucun CRON.md, seulement par DASHBOARD_BATCH (et
    # PUBLICATION_BATCH pour les publications) : sans eux
    # ici, sa ligne pourrait disparaître de cron.json sans qu'aucun test ne bronche.
    jobs = json.loads((Path(cron.config.BASE_DIR) / "cron.json").read_text())["jobs"]
    scheduled = {scheduled_batch(job["command"]) for job in jobs if "--batch" in job["command"]}

    declared = {task["batch"] for task in repo_system_tasks()} | {cron.DASHBOARD_BATCH, cron.PUBLICATION_BATCH}
    assert declared == scheduled


def test_every_system_task_points_at_a_module_that_exists():
    # Why: le point d'entrée n'est qu'un `from X import main` — une faute dans X ne se voit
    # qu'à 02:00 en production, sur une tâche qui ne laisse qu'un ImportError.
    for task in repo_system_tasks():
        tree = ast.parse(Path(task["cron_path"]).read_text())
        for node in (n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level == 0):
            assert importlib.util.find_spec(node.module) is not None, f"{task['slug']} → {node.module}"


def test_every_system_task_goes_through_the_shared_entry_point():
    # Why: le contrat commun (logs du produit, échec tracé, code retour) ne tient que si aucune
    # tâche ne peut l'oublier — sinon on revient aux quatre formes d'avant.
    for task in repo_system_tasks():
        tree = ast.parse(Path(task["cron_path"]).read_text())
        imported = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "web.cron_task"
            for alias in node.names
        }
        called = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}

        assert "run" in imported, task["slug"]
        assert "run" in called, task["slug"]


def test_two_heavy_tasks_at_most_run_together_while_another_lane_runs_light_ones():
    durations = {"lourd-1": 300_000, "lourd-2": 200_000, "lourd-3": 120_000, "leger": 1_000}
    light_ran = threading.Event()
    two_heavy = threading.Event()
    lock = threading.Lock()
    heavy_running = []
    peaks = []
    ran = []

    def run(task):
        slug = task["slug"]
        ran.append(slug)
        if slug == "leger":
            light_ran.set()
            return
        with lock:
            heavy_running.append(slug)
            peaks.append(len(heavy_running))
            if len(heavy_running) == 2:
                two_heavy.set()
        # Why: les deux premiers lourds s'attendent puis attendent le léger — avec un seul couloir
        # lourd, ou si le troisième guichet prenait un lourd, l'attente expirerait.
        assert two_heavy.wait(timeout=5)
        assert light_ran.wait(timeout=5)
        with lock:
            heavy_running.remove(slug)

    cron.run_in_lanes([make_task(slug) for slug in durations], durations, 3, run)

    assert sorted(ran) == sorted(durations)
    assert max(peaks) == 2


def test_a_single_lane_runs_the_longest_tasks_first():
    durations = {"court": 1_000, "lourd": 90_000, "moyen": 30_000}
    ran = []

    cron.run_in_lanes([make_task(slug) for slug in ["court", "inconnu", "lourd", "moyen"]], durations, 1, ran.append)

    assert [task["slug"] for task in ran] == ["lourd", "moyen", "court", "inconnu"]


@pytest.mark.parametrize("workers", [1, 3])
def test_a_parallel_batch_records_every_task_even_when_one_raises(mocker, workers):
    tasks = [make_task(slug, source=None) for slug in "abcde"]
    mocker.patch.object(cron, "discover_cron_tasks", return_value=tasks)
    mocker.patch.object(cron, "is_due", return_value=True)
    mocker.patch.object(cron, "last_success_durations", return_value={"c": 120_000, "d": 0})

    def execute(task, trigger, batch_run_id):
        if task["slug"] == "b":
            raise RuntimeError("bug")
        return {"slug": task["slug"], "status": "success", "duration_ms": 1, "output": ""}

    mocker.patch.object(cron, "execute_task", side_effect=execute)
    record_run = mocker.patch.object(cron, "record_run")

    results = cron.run_all(batch="maintenance", workers=workers)

    assert sorted(r["slug"] for r in results) == list("abcde")
    assert [c.args[0]["slug"] for c in record_run.call_args_list] == ["b"]


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"status": "timeout", "output": "KeyError: 'x'"}, "timeout"),
        ({"status": "failure", "output": "Traceback\n  File x\nKeyError: 'x'\n"}, "KeyError"),
        ({"status": "failure", "output": "ValueError: a\nhttpx.ReadTimeout: b"}, "httpx.ReadTimeout"),
        ({"status": "failure", "output": "Aucune donnée"}, "sortie en erreur"),
        ({"status": "failure", "output": None}, "sortie en erreur"),
    ],
)
def test_the_error_kind_is_the_last_exception_of_the_output(result, expected):
    assert cron.error_kind(result) == expected


def summary_result(slug, status, output="", started_at=datetime(2026, 10, 19, 6, 5, tzinfo=timezone.utc)):
    return {"slug": slug, "status": status, "output": output, "duration_ms": 1, "started_at": started_at}


@pytest.mark.parametrize(
    ("results", "expected", "absent"),
    [
        (
            [summary_result("ok", "success")],
            ["`tableaux-internes`", "1 tâche(s) en 30 min (50% du budget de 60 min), 2 guichet(s)", "Aucune en échec"],
            ["`ok`"],
        ),
        (
            [
                summary_result("ok", "success"),
                summary_result("recent", "timeout"),
                summary_result("ancien", "failure", "Traceback\nKeyError: 'x'"),
            ],
            ["2 en échec", "• `ancien` — KeyError, depuis le 02/10\n• `recent` — timeout, depuis le 19/10"],
            ["`ok`"],
        ),
    ],
)
def test_the_batch_summary_lists_every_failing_task_oldest_first(mocker, results, expected, absent):
    mocker.patch.object(
        cron, "failing_since", return_value={"ancien": datetime(2026, 10, 2, 6, 0, tzinfo=timezone.utc)}
    )
    notify = mocker.patch.object(cron.alerts, "notify_alert_channel")

    mocker.patch.object(cron, "unfinished_elsewhere", return_value=([], []))

    cron.notify_batch_summary(cron.DASHBOARD_BATCH, results, 1800, 3600, 2, {})

    message = notify.call_args.args[0]
    assert all(part in message for part in expected), message
    assert not any(part in message for part in absent), message


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        (
            [{**summary_result("deg", "degraded"), "failed_queries": 3}, summary_result("ok", "success")],
            ["Aucune en échec", "1 dégradée(s)", "• `deg` — 3 requête(s) en échec"],
        ),
        (
            [{**summary_result("deg", "degraded"), "failed_queries": 1}, summary_result("ko", "failure")],
            ["1 en échec", "1 dégradée(s)", "• `deg` — 1 requête(s) en échec"],
        ),
    ],
)
def test_the_batch_summary_counts_degraded_runs_apart_from_failures(mocker, results, expected):
    mocker.patch.object(cron, "failing_since", return_value={})
    mocker.patch.object(cron, "unfinished_elsewhere", return_value=([], []))
    notify = mocker.patch.object(cron.alerts, "notify_alert_channel")

    cron.notify_batch_summary(cron.PUBLICATION_BATCH, results, 60, None, 1, {})

    message = notify.call_args.args[0]
    assert all(part in message for part in expected), message


SIX_AM = datetime(2026, 11, 2, 6, 14, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("results", "age", "expected"),
    [
        ([summary_result("ok", "success")], timedelta(minutes=30), "délai dépassé"),
        ([summary_result("ko", "failure")], timedelta(minutes=30), "délai dépassé"),
        ([summary_result("ok", "success")], timedelta(seconds=30), "en cours"),
    ],
)
def test_the_batch_summary_names_what_never_finished_elsewhere(mocker, results, age, expected):
    mocker.patch.object(cron, "failing_since", return_value={})
    mocker.patch.object(cron, "utcnow", return_value=SIX_AM + age)
    mocker.patch.object(
        cron,
        "unfinished_elsewhere",
        return_value=(
            [("tableaux-publies", SIX_AM)],
            [{"app_slug": "offre-kyp4mo", "status": "running", "started_at": SIX_AM}],
        ),
    )
    notify = mocker.patch.object(cron.alerts, "notify_alert_channel")

    cron.notify_batch_summary(cron.DASHBOARD_BATCH, results, 1800, 3600, 2, {"offre-kyp4mo": 300})

    message = notify.call_args.args[0]
    assert "lot `tableaux-publies` depuis le 02/11 à 06:14 UTC" in message
    assert "tâche `offre-kyp4mo` depuis le 02/11 à 06:14 UTC" in message
    assert expected in message


def test_run_all_gives_the_summary_the_timeout_of_every_discovered_task(mocker):
    tasks = [make_task("a", source=None, batch=cron.DASHBOARD_BATCH), make_task("b", timeout=900, batch="xl")]
    mocker.patch.object(cron, "discover_cron_tasks", return_value=tasks)
    mocker.patch.object(cron, "is_due", return_value=True)
    mocker.patch.object(
        cron, "execute_task", return_value={"slug": "a", "status": "success", "duration_ms": 1, "output": ""}
    )
    summary = mocker.patch.object(cron, "notify_batch_summary")

    cron.run_all(batch=cron.DASHBOARD_BATCH)

    assert summary.call_args.args[-1] == {"a": 60, "b": 900}


def test_the_publications_batch_runs_in_a_large_container():
    # Why: en M, le lot a été tué le 02/11/2026 avec 25 publications non lancées.
    jobs = json.loads((Path(cron.config.BASE_DIR) / "cron.json").read_text())["jobs"]

    sizes = [job.get("size") for job in jobs if scheduled_batch(job["command"]) == cron.PUBLICATION_BATCH]

    assert sizes == ["L"]


@pytest.mark.parametrize(
    ("batch", "summaries"), [(cron.DASHBOARD_BATCH, 1), (cron.PUBLICATION_BATCH, 1), ("maintenance", 0)]
)
def test_only_the_dashboard_batches_send_their_morning_summary(mocker, batch, summaries):
    mocker.patch.object(cron, "discover_cron_tasks", return_value=[make_task("a", source=None, batch=batch)])
    mocker.patch.object(cron, "is_due", return_value=True)
    mocker.patch.object(
        cron, "execute_task", return_value={"slug": "a", "status": "success", "duration_ms": 1, "output": ""}
    )
    summary = mocker.patch.object(cron, "notify_batch_summary")

    cron.run_all(batch=batch, budget=3600, workers=2)

    assert summary.call_count == summaries
