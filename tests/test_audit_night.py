import logging
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import DataError

from web import audit_night, cron_task


@pytest.fixture(autouse=True)
def overdue(mocker):
    """Whether this week's pass is still to do; reading it takes a database."""
    return mocker.patch("web.audit_night.audit_weekly.overdue", return_value=False)


@pytest.fixture(autouse=True)
def reports(mocker):
    """The audit of reports, which takes a database."""
    return mocker.patch("web.audit_night.audit_reports.nightly", return_value=None)


@pytest.mark.parametrize(("audits", "ran"), [(True, ["nightly", "reports"]), (False, [])])
def test_the_cron_task_audits_only_where_conversations_are_audited(mocker, reports, audits, ran):
    done = []
    reports.side_effect = lambda *args: done.append("reports")
    mocker.patch("web.audit_night.config.ENV", mocker.Mock(audits_conversations=audits))
    mocker.patch("web.audit_night.audit_run.nightly", side_effect=lambda *args: done.append("nightly"))

    audit_night.tonight()

    assert done == ran


@pytest.mark.parametrize(
    ("arguments", "still_to_do", "ran"),
    [
        ([], True, ["weekly", "nightly", "reports"]),
        ([], False, ["nightly", "reports"]),
        (["--weekly"], False, ["weekly", "nightly", "reports"]),
        (["--only-weekly"], False, ["weekly"]),
        (["--unaudited", "--after", "10"], True, ["unaudited"]),
    ],
)
def test_a_night_does_the_weekly_pass_still_to_do_or_asked_for_then_the_conversations_then_the_reports(
    mocker, overdue, reports, arguments, still_to_do, ran
):
    done = []
    reports.side_effect = lambda *args: done.append("reports")
    overdue.return_value = still_to_do
    mocker.patch("sys.argv", ["audit_night", *arguments])
    mocker.patch("web.audit_night.audit_run.nightly", side_effect=lambda *args: done.append("nightly"))
    mocker.patch("web.audit_night.audit_run.open_run", side_effect=lambda *args, **kwargs: done.append("unaudited"))
    mocker.patch("web.audit_night.audit_weekly.weekly", side_effect=lambda policy: done.append("weekly"))

    audit_night.main()

    assert done == ran


def test_a_weekly_pass_that_fails_does_not_cost_the_night_its_audit(mocker, overdue):
    overdue.return_value = True
    mocker.patch("web.audit_night.alerts.notify_alert_channel")
    mocker.patch("web.audit_night.audit_weekly.weekly", side_effect=ValueError)
    nightly = mocker.patch("web.audit_night.audit_run.nightly", return_value=None)

    with pytest.raises(RuntimeError, match="la passe hebdomadaire a échoué"):
        audit_night.night(audit_night.Policy())

    nightly.assert_called_once()


def test_a_night_of_conversations_that_fails_does_not_skip_the_reports(mocker, reports):
    mocker.patch("web.audit_night.alerts.notify_alert_channel")
    mocker.patch("web.audit_night.audit_run.nightly", side_effect=ValueError)

    with pytest.raises(RuntimeError, match="la nuit a échoué"):
        audit_night.night(audit_night.Policy())

    reports.assert_called_once()


def test_a_night_that_crashes_says_so_in_the_channel_without_any_content(mocker):
    mocker.patch("sys.argv", ["audit_night"])
    mocker.patch("web.audit_night.audit_run.nightly", side_effect=KeyError("postgresql://app:hunter2secret@db"))
    posted = mocker.patch("web.audit_night.alerts.notify_alert_channel")

    with pytest.raises(RuntimeError, match="KeyError"):
        audit_night.main()

    (message,) = posted.call_args.args
    assert "KeyError" in message
    assert "hunter2secret" not in message


@pytest.mark.parametrize(("arguments", "still_to_do"), [(["--only-weekly"], False), ([], True)])
def test_a_weekly_pass_that_crashes_says_so_in_the_channel_without_any_content(mocker, overdue, arguments, still_to_do):
    overdue.return_value = still_to_do
    mocker.patch("sys.argv", ["audit_night", *arguments])
    mocker.patch("web.audit_night.audit_run.nightly", return_value=None)
    mocker.patch("web.audit_night.audit_weekly.weekly", side_effect=KeyError("postgresql://app:hunter2secret@db"))
    posted = mocker.patch("web.audit_night.alerts.notify_alert_channel")

    with pytest.raises(RuntimeError, match="KeyError"):
        audit_night.main()

    (message,) = posted.call_args.args
    assert "passe hebdomadaire a échoué (KeyError)" in message
    assert "hunter2secret" not in message


def test_an_audit_of_reports_that_crashes_says_so_in_the_channel_without_any_content(mocker, reports):
    mocker.patch("web.audit_night.audit_run.nightly", return_value=None)
    reports.side_effect = KeyError("postgresql://app:hunter2secret@db")
    posted = mocker.patch("web.audit_night.alerts.notify_alert_channel")

    with pytest.raises(RuntimeError, match="KeyError"):
        audit_night.night(audit_night.Policy())

    (message,) = posted.call_args.args
    assert "l'audit des rapports a échoué (KeyError)" in message
    assert "hunter2secret" not in message


QUOTE = "Bonjour, je cherche un poste de menuisier"


def fail_quoting_a_conversation(*args):
    try:
        raise ValueError(QUOTE)
    except ValueError as cause:
        raise DataError("insert into audit_findings", {"evidence": QUOTE}, cause) from cause


@pytest.mark.parametrize("slack_down", [False, True])
def test_the_output_of_a_failed_task_names_the_class_of_the_errors_and_quotes_nothing(
    mocker, overdue, caplog, slack_down
):
    overdue.return_value = True
    caplog.set_level(logging.DEBUG)
    mocker.patch.object(cron_task, "setup_logging")
    mocker.patch("web.config.ENV", mocker.Mock(audits_conversations=True, posts_alerts=True))
    mocker.patch("web.config.SLACK_BOT_TOKEN", "jeton")
    mocker.patch("web.config.SLACK_ALERT_CHANNEL", "alertes")
    mocker.patch("web.alerts.post_message", side_effect=OSError("Slack injoignable") if slack_down else None)
    mocker.patch("web.audit_night.audit_run.nightly", side_effect=fail_quoting_a_conversation)
    mocker.patch("web.audit_night.audit_weekly.weekly", side_effect=fail_quoting_a_conversation)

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
