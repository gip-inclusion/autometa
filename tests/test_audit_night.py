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
