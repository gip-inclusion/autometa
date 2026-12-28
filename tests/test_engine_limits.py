"""Clé de limite partagée par les workers, lue par les prompts courts, pilotable à la main."""

import threading
import time
from datetime import datetime, timedelta, timezone

import fakeredis
import pytest

from web import engine_limits


@pytest.fixture
def fake_redis(mocker):
    client = fakeredis.FakeRedis(decode_responses=True)
    mocker.patch.object(engine_limits.redis.Redis, "from_url", return_value=client)
    return client


def test_backend_is_limited_reads_the_key_the_runner_writes(fake_redis):
    """Une clé divergente rendrait le garde-fou muet sans que rien ne le signale."""
    assert engine_limits.backend_is_limited("cli") is False
    fake_redis.set("autometa:limit:cli", "1")
    assert engine_limits.backend_is_limited("cli") is True


def test_a_redis_outage_does_not_block_short_prompts(mocker):
    """Panne Redis : on préfère un titre qui échoue en aval à un titre jamais tenté."""
    mocker.patch.object(engine_limits.redis.Redis, "from_url", side_effect=engine_limits.redis.RedisError("down"))

    assert engine_limits.backend_is_limited("cli") is False


def test_dod_3_a_silent_redis_does_not_hold_short_prompts(silent_redis):
    """Une connexion muette vaut une panne : le titre part après quelques secondes au plus."""
    result = []
    worker = threading.Thread(target=lambda: result.append(engine_limits.backend_is_limited("cli")), daemon=True)
    worker.start()
    worker.join(3)

    assert result == [False]


def test_an_operator_can_simulate_then_clear_a_limit(fake_redis):
    engine_limits.main(["simulate", "cli", "--seconds", "600"])
    assert 590 < fake_redis.ttl("autometa:limit:cli") <= 600

    engine_limits.main(["clear", "cli"])
    assert not fake_redis.exists("autometa:limit:cli")


@pytest.mark.parametrize(("backend", "forgotten"), [("cli", True), ("ollama", False)])
def test_clearing_claude_also_forgets_its_usage(fake_redis, backend, forgotten):
    engine_limits.record_usage(_event(seven_day=SEVEN_DAY))

    engine_limits.main(["clear", backend])

    assert (engine_limits.claude_usage() == engine_limits.Usage()) is forgotten


FIVE_HOUR = {"utilization": 0.16, "resetsAt": 1798242000, "status": "allowed"}
SEVEN_DAY = {"utilization": 0.31, "resetsAt": 1798257600, "status": "allowed"}


def _event(**windows):
    return {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": windows}}


def test_a_recorded_usage_is_read_back_with_the_time_it_was_taken(fake_redis, mocker):
    taken_at = datetime(2026, 12, 25, 20, 0, tzinfo=timezone.utc)
    mocker.patch("web.engine_limits.utcnow", return_value=taken_at)

    engine_limits.record_usage(_event(five_hour=FIVE_HOUR, seven_day=SEVEN_DAY))
    usage = engine_limits.claude_usage()

    assert usage.taken_at == taken_at
    assert (usage.five_hour.utilization, usage.seven_day.utilization) == (0.16, 0.31)
    assert usage.five_hour.resets_at == datetime(2026, 12, 25, 23, 40, tzinfo=timezone.utc)
    assert usage.limited_until is None


@pytest.mark.parametrize(
    "five_hour",
    [
        None,
        "16 %",
        {"utilization": 0.16},
        {"resetsAt": 1798242000},
        {"utilization": 16, "resetsAt": 1798242000},
        {"utilization": float("nan"), "resetsAt": 1798242000},
        {"utilization": 0.16, "resetsAt": "bientôt"},
        {"utilization": 0.16, "resetsAt": 1e300},
    ],
)
def test_an_unreadable_window_leaves_the_other_one_usable(fake_redis, five_hour):
    engine_limits.record_usage(_event(five_hour=five_hour, seven_day=SEVEN_DAY))
    usage = engine_limits.claude_usage()

    assert usage.five_hour is None
    assert usage.seven_day.utilization == 0.31


@pytest.mark.parametrize(
    "event",
    [
        {"type": "rate_limit_event"},
        {"type": "rate_limit_event", "rate_limit_info": "allowed"},
        {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": [1]}},
        _event(),
        _event(five_hour="?", seven_day="?"),
    ],
)
def test_an_event_without_any_window_keeps_the_previous_reading(fake_redis, event):
    engine_limits.record_usage(_event(five_hour=FIVE_HOUR))

    engine_limits.record_usage(event)

    assert engine_limits.claude_usage().five_hour.utilization == 0.16


def test_without_reading_the_usage_is_empty(fake_redis):
    assert engine_limits.claude_usage() == engine_limits.Usage()


def test_a_corrupt_reading_counts_as_none(fake_redis):
    fake_redis.set("autometa:usage:cli", "{pas du json")

    assert engine_limits.claude_usage() == engine_limits.Usage()


def test_a_window_past_its_limit_is_kept(fake_redis):
    engine_limits.record_usage(_event(five_hour={**FIVE_HOUR, "utilization": 1.02}))

    assert engine_limits.claude_usage().five_hour.utilization == 1.02


def test_a_corrupt_reading_does_not_hide_a_reached_limit(fake_redis):
    fake_redis.set("autometa:usage:cli", "{pas du json")
    fake_redis.set("autometa:limit:cli", "1", ex=600)

    assert engine_limits.claude_usage().limited_until


def test_a_reached_limit_is_told_with_the_time_it_ends(fake_redis):
    end = int(time.time()) + 600
    fake_redis.set("autometa:limit:cli", "1", exat=end)

    assert engine_limits.claude_usage().limited_until == datetime.fromtimestamp(end, timezone.utc)


def test_a_silent_redis_neither_breaks_nor_holds_the_usage(silent_redis):
    started = time.monotonic()

    engine_limits.record_usage(_event(five_hour=FIVE_HOUR))

    assert engine_limits.claude_usage() == engine_limits.Usage()
    assert time.monotonic() - started < 2


NOW = datetime(2026, 12, 25, 20, 0, tzinfo=timezone.utc)


def _usage(mocker, five_hour=None, week=None, backend="cli", **more):
    """Un relevé à NOW : chaque fenêtre est donnée par sa part et ce qu'il lui reste avant la remise à zéro."""
    mocker.patch("web.engine_limits.utcnow", return_value=NOW)
    mocker.patch("web.engine_limits.config.AGENT_BACKEND", backend)
    windows = {
        name: {"utilization": window[0], "resetsAt": NOW + window[1]}
        for name, window in (("five_hour", five_hour), ("seven_day", week))
        if window
    }
    return engine_limits.Usage(**windows, **more)


@pytest.mark.parametrize(
    ("windows", "holds"),
    [
        ({}, None),
        ({"five_hour": (0.69, timedelta(hours=2))}, None),
        ({"five_hour": (0.70, timedelta(hours=2))}, "5 heures à 70 %"),
        ({"five_hour": (1.02, timedelta(hours=2))}, "5 heures à 100 %"),
        ({"five_hour": (0.95, timedelta(0))}, None),
        ({"week": (0.80, timedelta(days=5))}, "semaine à 80 %"),
        ({"week": (0.80, timedelta(days=1))}, None),
        ({"week": (0.69, timedelta(days=6))}, None),
        ({"week": (0.95, timedelta(days=-1))}, None),
        ({"five_hour": (0.72, timedelta(hours=2)), "week": (0.90, timedelta(hours=12))}, "5 heures à 72 %"),
        (
            {"five_hour": (0.72, timedelta(hours=2)), "week": (0.90, timedelta(days=3))},
            "5 heures à 72 %, semaine à 90 %",
        ),
        ({"five_hour": (0.95, timedelta(hours=2)), "backend": "cli-ollama"}, None),
    ],
)
def test_background_work_waits_for_the_windows_that_count(mocker, windows, holds):
    assert _usage(mocker, **windows).holds_background == holds


@pytest.mark.parametrize(
    ("week", "on_time"),
    [
        (None, False),
        ((0.69, timedelta(days=1)), False),
        ((0.80, timedelta(days=1)), True),
        ((0.80, timedelta(days=5)), False),
    ],
)
def test_a_full_week_is_on_time_when_it_fills_slower_than_it_passes(mocker, week, on_time):
    assert _usage(mocker, week=week).week_on_time is on_time


@pytest.mark.parametrize(
    ("usage", "said"),
    [
        ({"five_hour": (0.5, timedelta(hours=2))}, None),
        ({"five_hour": (0.78, timedelta(hours=2))}, "usage de Claude élevé (5 heures à 78 %)"),
        ({"limited_until": NOW + timedelta(hours=2)}, "limite d'usage de Claude atteinte"),
    ],
    ids=["normal", "high", "limit"],
)
def test_held_work_is_told_what_it_waits_for(mocker, usage, said):
    mocker.patch("web.engine_limits.claude_usage", return_value=_usage(mocker, **usage))

    assert engine_limits.background_hold() == said


@pytest.mark.parametrize(
    ("later", "kept"),
    [
        ({"utilization": 0.5}, 0.9),
        ({"utilization": 0.95}, 0.95),
        ({"utilization": 0.05, "resetsAt": FIVE_HOUR["resetsAt"] + 18000}, 0.05),
        ({"utilization": 0.95, "resetsAt": FIVE_HOUR["resetsAt"] - 18000}, 0.9),
        ({"utilization": 0.5, "resetsAt": FIVE_HOUR["resetsAt"] + 1}, 0.9),
        ({"utilization": 0.95, "resetsAt": FIVE_HOUR["resetsAt"] - 1}, 0.95),
    ],
    ids=[
        "a late, lower one",
        "a higher one",
        "the next window",
        "a late one of the previous window",
        "a lower one, a second later",
        "a higher one, a second earlier",
    ],
)
@pytest.mark.parametrize("window", ["five_hour", "seven_day"])
def test_a_reading_never_lowers_a_window_nor_brings_the_previous_one_back(fake_redis, window, later, kept):
    engine_limits.record_usage(_event(**{window: {**FIVE_HOUR, "utilization": 0.9}}))

    engine_limits.record_usage(_event(**{window: {**FIVE_HOUR, **later}}))

    assert getattr(engine_limits.claude_usage(), window).utilization == kept


@pytest.mark.parametrize(
    ("windows", "busy"),
    [
        ({"five_hour": (0.84, timedelta(hours=2))}, None),
        ({"five_hour": (0.85, timedelta(hours=2))}, "5 heures à 85 %"),
        ({"week": (0.90, timedelta(days=3))}, "semaine à 90 %"),
        ({"week": (0.90, timedelta(hours=12))}, None),
        ({"five_hour": (0.95, timedelta(hours=2)), "limited_until": NOW + timedelta(hours=2)}, None),
    ],
)
def test_new_conversations_open_on_the_lighter_model_near_the_limit_but_not_at_it(mocker, windows, busy):
    assert _usage(mocker, **windows).opens_on_busy_model == busy


@pytest.mark.parametrize(("left", "kept"), [(timedelta(hours=2), 0.85), (timedelta(0), None)], ids=["running", "over"])
@pytest.mark.parametrize(("missing", "other"), [("five_hour", "seven_day"), ("seven_day", "five_hour")])
def test_a_window_missing_from_a_reading_is_kept_until_it_is_over(fake_redis, mocker, missing, other, left, kept):
    mocker.patch("web.engine_limits.utcnow", return_value=NOW)
    resets_at = int((NOW + left).timestamp())
    engine_limits.record_usage(_event(**{missing: {"utilization": 0.85, "resetsAt": resets_at}}))

    engine_limits.record_usage(_event(**{other: FIVE_HOUR}))

    usage = engine_limits.claude_usage()
    assert getattr(usage, other).utilization == FIVE_HOUR["utilization"]
    assert (getattr(usage, missing) and getattr(usage, missing).utilization) == kept
