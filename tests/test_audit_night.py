import pytest

from web import audit_night


@pytest.mark.parametrize(("audits", "started"), [(True, [("python -m web.audit_night", "L")]), (False, [])])
def test_the_audit_is_launched_in_its_own_container_only_where_conversations_are_audited(mocker, audits, started):
    mocker.patch("web.audit_night.config.ENV", mocker.Mock(audits_conversations=audits))
    start = mocker.patch("web.audit_night.scalingo.start_one_off")

    audit_night.launch()

    assert [(call.args[0], call.kwargs["size"]) for call in start.call_args_list] == started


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

    with pytest.raises(KeyError):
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

    with pytest.raises(RuntimeError, match="still running"):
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

    with pytest.raises(KeyError):
        audit_night.main()

    (message,) = posted.call_args.args
    assert "passe hebdomadaire a échoué (KeyError)" in message
    assert "hunter2secret" not in message
