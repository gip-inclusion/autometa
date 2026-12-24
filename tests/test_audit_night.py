import logging
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import DataError

from web import audit_night, cron_task


@pytest.mark.parametrize(("audits", "ran"), [(True, ["nightly"]), (False, [])])
def test_the_cron_task_audits_only_where_conversations_are_audited(mocker, audits, ran):
    done = []
    mocker.patch("web.audit_night.config.ENV", mocker.Mock(audits_conversations=audits))
    mocker.patch("web.audit_night.audit_run.nightly", side_effect=lambda *args: done.append("nightly"))
    mocker.patch("web.audit_night.utcnow", return_value=mocker.Mock(weekday=lambda: 3))

    audit_night.tonight()

    assert done == ran


@pytest.mark.parametrize(
    ("arguments", "weekday", "ran"),
    [
        ([], 0, ["nightly", "weekly"]),
        ([], 3, ["nightly"]),
        (["--weekly"], 3, ["nightly", "weekly"]),
        (["--only-weekly"], 3, ["weekly"]),
        (["--unaudited", "--after", "10"], 0, ["unaudited"]),
    ],
)
def test_the_night_runs_the_nightly_audit_and_on_mondays_the_weekly_pass(mocker, arguments, weekday, ran):
    done = []
    mocker.patch("sys.argv", ["audit_night", *arguments])
    mocker.patch("web.audit_night.audit_run.nightly", side_effect=lambda *args: done.append("nightly"))
    mocker.patch("web.audit_night.audit_run.open_run", side_effect=lambda *args, **kwargs: done.append("unaudited"))
    mocker.patch("web.audit_night.audit_weekly.weekly", side_effect=lambda policy: done.append("weekly"))
    mocker.patch("web.audit_night.utcnow", return_value=mocker.Mock(weekday=lambda: weekday))

    audit_night.main()

    assert done == ran


def test_a_night_that_crashes_says_so_in_the_channel_without_any_content(mocker):
    mocker.patch("sys.argv", ["audit_night"])
    mocker.patch("web.audit_night.audit_run.nightly", side_effect=KeyError("postgresql://app:hunter2secret@db"))
    mocker.patch("web.audit_night.utcnow", return_value=mocker.Mock(weekday=lambda: 3))
    posted = mocker.patch("web.audit_night.alerts.notify_alert_channel")

    with pytest.raises(RuntimeError, match="KeyError"):
        audit_night.main()

    (message,) = posted.call_args.args
    assert "KeyError" in message
    assert "hunter2secret" not in message


def test_a_monday_night_that_crashes_still_tries_the_weekly_pass_then_fails(mocker):
    done = []
    mocker.patch("sys.argv", ["audit_night"])
    mocker.patch("web.audit_night.audit_run.nightly", side_effect=RuntimeError("still running"))
    mocker.patch("web.audit_night.audit_weekly.weekly", side_effect=lambda policy: done.append("weekly"))
    mocker.patch("web.audit_night.utcnow", return_value=mocker.Mock(weekday=lambda: 0))
    posted = mocker.patch("web.audit_night.alerts.notify_alert_channel")

    with pytest.raises(RuntimeError, match="la nuit a échoué"):
        audit_night.main()

    assert done == ["weekly"]
    assert "RuntimeError" in posted.call_args.args[0]


@pytest.mark.parametrize(("arguments", "weekday"), [(["--only-weekly"], 3), ([], 0)])
def test_a_weekly_pass_that_crashes_says_so_in_the_channel_without_any_content(mocker, arguments, weekday):
    mocker.patch("sys.argv", ["audit_night", *arguments])
    mocker.patch("web.audit_night.audit_run.nightly", return_value=None)
    mocker.patch("web.audit_night.audit_weekly.weekly", side_effect=KeyError("postgresql://app:hunter2secret@db"))
    mocker.patch("web.audit_night.utcnow", return_value=mocker.Mock(weekday=lambda: weekday))
    posted = mocker.patch("web.audit_night.alerts.notify_alert_channel")

    with pytest.raises(RuntimeError, match="KeyError"):
        audit_night.main()

    (message,) = posted.call_args.args
    assert "passe hebdomadaire a échoué (KeyError)" in message
    assert "hunter2secret" not in message


QUOTE = "Bonjour, je cherche un poste de menuisier"


def fail_quoting_a_conversation(*args):
    try:
        raise ValueError(QUOTE)
    except ValueError as cause:
        raise DataError("insert into audit_findings", {"evidence": QUOTE}, cause) from cause


@pytest.mark.parametrize("slack_down", [False, True])
def test_the_output_of_a_failed_task_names_the_class_of_the_errors_and_quotes_nothing(mocker, caplog, slack_down):
    caplog.set_level(logging.DEBUG)
    mocker.patch.object(cron_task, "setup_logging")
    mocker.patch("web.config.ENV", mocker.Mock(audits_conversations=True, posts_alerts=True))
    mocker.patch("web.config.SLACK_BOT_TOKEN", "jeton")
    mocker.patch("web.config.SLACK_ALERT_CHANNEL", "alertes")
    mocker.patch("web.alerts.post_message", side_effect=OSError("Slack injoignable") if slack_down else None)
    mocker.patch("web.audit_night.audit_run.nightly", side_effect=fail_quoting_a_conversation)
    mocker.patch("web.audit_night.audit_weekly.weekly", side_effect=fail_quoting_a_conversation)
    mocker.patch("web.audit_night.utcnow", return_value=mocker.Mock(weekday=lambda: 0))

    with pytest.raises(SystemExit):
        cron_task.run(audit_night.tonight)

    assert "la nuit a échoué (DataError)" in caplog.text
    assert "la passe hebdomadaire a échoué (DataError)" in caplog.text
    assert ("Slack injoignable" in caplog.text) is slack_down
    assert QUOTE not in caplog.text


def test_the_output_of_a_night_that_ends_well_names_no_conversation(mocker, caplog):
    caplog.set_level(logging.INFO)
    run = SimpleNamespace(id=7, status="closed", stats={"unaudited_conversations": ["conv-aaa"]})
    mocker.patch("web.audit_night.audit_run.nightly", return_value=run)
    mocker.patch("web.audit_night.audit_weekly.weekly", return_value=run)

    audit_night.night(audit_night.Policy(), weekly=True)

    assert "run 7 closed" in caplog.text
    assert "conv-aaa" not in caplog.text
