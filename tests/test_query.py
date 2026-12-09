"""Tests for lib/query.py — the public query API."""

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError

from lib import query


def test_query_module_imports():
    from lib import query

    assert hasattr(query, "execute_query")
    assert hasattr(query, "execute_metabase_query")
    assert hasattr(query, "execute_matomo_query")
    assert hasattr(query, "CallerType")
    assert hasattr(query, "QueryResult")
    assert hasattr(query, "MatomoAPI")
    assert hasattr(query, "MetabaseAPI")
    assert hasattr(query, "MatomoError")
    assert hasattr(query, "MetabaseError")


def test_caller_type_enum():
    from lib.query import CallerType

    assert CallerType.AGENT.value == "agent"
    assert CallerType.APP.value == "app"
    assert CallerType.CRON.value == "cron"


def test_query_result_dataclass():
    from lib.query import QueryResult

    result = QueryResult(success=True, data={"test": 1}, execution_time_ms=100)
    assert result.success is True
    assert result.data == {"test": 1}
    assert result.error is None
    assert result.execution_time_ms == 100


def test_public_api_exports():
    from lib import query

    assert hasattr(query, "execute_query")
    assert hasattr(query, "execute_metabase_query")
    assert hasattr(query, "execute_matomo_query")
    assert hasattr(query, "MatomoAPI")
    assert hasattr(query, "MetabaseAPI")


def metabase_api_mock(mocker):
    from lib.metabase import QueryResult as MetabaseQueryResult

    mock_result = MetabaseQueryResult(
        columns=["id", "name"],
        rows=[[1, "test"]],
        row_count=1,
    )
    mock_api = mocker.MagicMock()
    mock_api.execute_sql.return_value = mock_result
    mock_api.execute_card.return_value = mock_result
    mock_api.caller = "agent"
    return mock_api


def test_execute_metabase_sql(mocker):
    from lib.query import CallerType, execute_metabase_query

    mock_api = metabase_api_mock(mocker)
    mocker.patch("lib.query.get_metabase", return_value=mock_api)

    result = execute_metabase_query(
        instance="stats",
        caller=CallerType.AGENT,
        sql="SELECT 1",
        database_id=2,
    )

    assert result.success is True
    assert result.data["row_count"] == 1
    mock_api.execute_sql.assert_called_once()


def test_execute_metabase_sql_passes_bound_params(mocker):
    from lib.query import CallerType, execute_metabase_query

    mock_api = metabase_api_mock(mocker)
    mocker.patch("lib.query.get_metabase", return_value=mock_api)

    execute_metabase_query(
        instance="stats", caller=CallerType.AGENT, sql="SELECT {{n}}", database_id=2, params={"n": 1}
    )

    mock_api.execute_sql.assert_called_once_with("SELECT {{n}}", timeout=60, params={"n": 1})


def test_execute_metabase_card(mocker):
    from lib.query import CallerType, execute_metabase_query

    mock_api = metabase_api_mock(mocker)
    mocker.patch("lib.query.get_metabase", return_value=mock_api)

    result = execute_metabase_query(
        instance="stats",
        caller=CallerType.AGENT,
        card_id=123,
    )

    assert result.success is True
    mock_api.execute_card.assert_called_once_with(123, timeout=60)


def test_execute_metabase_requires_sql_or_card(mocker):
    from lib.query import CallerType, execute_metabase_query

    mock_api = metabase_api_mock(mocker)
    mocker.patch("lib.query.get_metabase", return_value=mock_api)

    result = execute_metabase_query(
        instance="stats",
        caller=CallerType.AGENT,
    )

    assert result.success is False
    assert "sql+database_id or card_id" in result.error


def test_execute_matomo_query(mocker):
    from lib.query import CallerType, execute_matomo_query

    mock_api = mocker.MagicMock()
    mock_api.request.return_value = {"nb_visits": 100}
    mock_api.caller = "agent"
    mocker.patch("lib.query.get_matomo", return_value=mock_api)

    result = execute_matomo_query(
        instance="inclusion",
        caller=CallerType.AGENT,
        method="VisitsSummary.get",
        params={"idSite": 117, "period": "month", "date": "2025-12-01"},
    )

    assert result.success is True
    assert result.data == {"nb_visits": 100}
    mock_api.request.assert_called_once()


def test_list_metabase_models(mocker):
    from lib.query import CallerType, list_metabase_models

    mock_api = mocker.MagicMock()
    mock_api.list_models.return_value = [{"id": 1, "name": "Model A"}, {"id": 2, "name": "Model B"}]
    mock_api.caller = "agent"
    mocker.patch("lib.query.get_metabase", return_value=mock_api)

    result = list_metabase_models(instance="data_inclusion", caller=CallerType.AGENT)

    assert result.success is True
    assert len(result.data) == 2
    mock_api.list_models.assert_called_once()


def test_list_metabase_models_error(mocker):
    from lib.metabase import MetabaseError
    from lib.query import CallerType, list_metabase_models

    mock_api = mocker.MagicMock()
    mock_api.list_models.side_effect = MetabaseError("HTTP 401: Unauthorized")
    mocker.patch("lib.query.get_metabase", return_value=mock_api)

    result = list_metabase_models(instance="data_inclusion", caller=CallerType.AGENT)

    assert result.success is False
    assert "401" in result.error


@pytest.mark.parametrize(
    "source, kwargs, patched",
    [
        (
            "metabase",
            {"instance": "stats", "sql": "SELECT 1", "database_id": 2},
            "lib.query.execute_metabase_query",
        ),
        (
            "matomo",
            {"instance": "inclusion", "method": "VisitsSummary.get", "params": {"idSite": 117}},
            "lib.query.execute_matomo_query",
        ),
        (
            "data_inclusion",
            {"instance": "datawarehouse", "sql": "SELECT 1"},
            "lib.query.execute_data_inclusion_query",
        ),
        (
            "autometa_tables_db",
            {"instance": "default", "sql": "SELECT 1"},
            "lib.query.execute_autometa_tables_query",
        ),
    ],
)
def test_execute_query_routes_to_source(mocker, source, kwargs, patched):
    from lib.query import CallerType, QueryResult, execute_query

    mock_executor = mocker.patch(patched)
    mock_executor.return_value = QueryResult(success=True, data={})

    execute_query(source=source, caller=CallerType.AGENT, **kwargs)

    mock_executor.assert_called_once()


def test_execute_query_forwards_appli_monrecap_arguments(mocker):
    from lib.query import CallerType, QueryResult, execute_query

    spy = mocker.patch("lib.query.execute_appli_monrecap_query", return_value=QueryResult(success=True, data={}))

    execute_query(
        source="appli_monrecap", instance="", caller=CallerType.APP, sql="SELECT :x", params={"x": 1}, timeout=30
    )

    spy.assert_called_once_with(sql="SELECT :x", caller=CallerType.APP, params={"x": 1}, timeout=30)


def test_execute_query_unknown_source():
    from lib.query import CallerType, execute_query

    result = execute_query(
        source="unknown",
        instance="test",
        caller=CallerType.AGENT,
    )

    assert result.success is False
    assert "Unknown source" in result.error


def test_reads_conversation_id_from_env(mocker):
    from lib.metabase import QueryResult as MetabaseQueryResult
    from lib.query import CallerType, execute_metabase_query

    mock_result = MetabaseQueryResult(columns=["x"], rows=[[1]], row_count=1)
    mock_api = mocker.MagicMock()
    mock_api.execute_sql.return_value = mock_result
    mock_api.caller = "agent"
    mocker.patch("lib.query.get_metabase", return_value=mock_api)
    mocker.patch.dict("os.environ", {"MATOMETA_CONVERSATION_ID": "env-conv-123"})

    result = execute_metabase_query(
        instance="stats",
        caller=CallerType.AGENT,
        sql="SELECT 1",
        database_id=2,
    )

    assert result.success is True


@pytest.mark.external
def test_query_integration_metabase_query_executes():
    from lib.query import CallerType, execute_metabase_query

    result = execute_metabase_query(
        instance="stats",
        caller=CallerType.AGENT,
        sql="SELECT 1 as test",
        database_id=2,
    )

    assert result.success is True
    assert result.data["row_count"] == 1


@pytest.mark.external
def test_query_integration_matomo_query_executes():
    from lib.query import CallerType, execute_matomo_query

    result = execute_matomo_query(
        instance="inclusion",
        caller=CallerType.AGENT,
        method="SitesManager.getSitesWithAtLeastViewAccess",
        params={},
    )

    assert result.success is True
    assert isinstance(result.data, list)


def _install_span_exporter(mocker):
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    mocker.patch("lib.query.tracer", trace.get_tracer("lib.query"))
    return exporter


def test_metabase_query_emits_span_with_semantic_attributes(mocker):
    from lib.query import CallerType, execute_metabase_query

    exporter = _install_span_exporter(mocker)
    mock_api = metabase_api_mock(mocker)
    mocker.patch("lib.query.get_metabase", return_value=mock_api)

    execute_metabase_query(instance="stats", caller=CallerType.AGENT, sql="SELECT 1", database_id=2)

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    span = spans[0]
    assert span.name == "metabase.query"
    assert span.attributes["db.system"] == "metabase"
    assert span.attributes["metabase.instance"] == "stats"
    assert span.attributes["metabase.caller"] == "agent"
    assert span.attributes["result.success"] is True
    assert span.attributes["result.row_count"] == 1
    assert len(span.attributes["db.statement.hash"]) == 16


def test_list_metabase_models_sets_row_count_from_list_length(mocker):
    from lib.query import CallerType, list_metabase_models

    exporter = _install_span_exporter(mocker)
    mock_api = mocker.MagicMock()
    mock_api.list_models.return_value = [{"id": 1}, {"id": 2}, {"id": 3}]
    mocker.patch("lib.query.get_metabase", return_value=mock_api)

    list_metabase_models(instance="stats", caller=CallerType.AGENT)

    span = exporter.get_finished_spans()[0]
    assert span.name == "metabase.list_models"
    assert span.attributes["result.row_count"] == 3


def test_matomo_query_records_error_status_on_failure(mocker):
    from opentelemetry.trace import StatusCode

    from lib.matomo import MatomoError
    from lib.query import CallerType, execute_matomo_query

    exporter = _install_span_exporter(mocker)
    mock_api = mocker.MagicMock()
    mock_api.request.side_effect = MatomoError("boom")
    mocker.patch("lib.query.get_matomo", return_value=mock_api)

    execute_matomo_query(instance="inclusion", caller=CallerType.AGENT, method="Foo.bar")

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    span = spans[0]
    assert span.name == "matomo.query"
    assert span.attributes["matomo.method"] == "Foo.bar"
    assert span.attributes["result.success"] is False
    assert span.attributes["error.message"] == "boom"
    assert span.status.status_code == StatusCode.ERROR


def test_metabase_query_emits_completion_log(mocker, caplog):
    import logging

    from lib.query import CallerType, execute_metabase_query

    mock_api = metabase_api_mock(mocker)
    mocker.patch("lib.query.get_metabase", return_value=mock_api)

    with caplog.at_level(logging.INFO, logger="lib.query"):
        execute_metabase_query(instance="stats", caller=CallerType.AGENT, sql="SELECT 1", database_id=2)

    matches = [r for r in caplog.records if r.message == "metabase.query"]
    assert len(matches) == 1
    record = matches[0]
    assert getattr(record, "db.system") == "metabase"
    assert getattr(record, "metabase.instance") == "stats"
    assert getattr(record, "query.success") is True
    assert getattr(record, "query.row_count") == 1
    assert isinstance(getattr(record, "query.duration"), int)


def test_matomo_query_completion_log_includes_error(mocker, caplog):
    import logging

    from lib.matomo import MatomoError
    from lib.query import CallerType, execute_matomo_query

    mock_api = mocker.MagicMock()
    mock_api.request.side_effect = MatomoError("boom")
    mocker.patch("lib.query.get_matomo", return_value=mock_api)

    with caplog.at_level(logging.INFO, logger="lib.query"):
        execute_matomo_query(instance="inclusion", caller=CallerType.AGENT, method="Foo.bar")

    matches = [r for r in caplog.records if r.message == "matomo.query"]
    assert len(matches) == 1
    record = matches[0]
    assert getattr(record, "query.success") is False
    assert getattr(record, "query.error.message") == "boom"


def test_query_error_logs_and_traces_only_the_first_line_of_the_error(mocker, caplog):
    import logging

    from lib.metabase import MetabaseError
    from lib.query import CallerType, execute_metabase_query

    exporter = _install_span_exporter(mocker)
    mock_api = metabase_api_mock(mocker)
    mock_api.execute_sql.side_effect = MetabaseError(
        'ERROR: null value in column "webinar_id" violates not-null constraint\n'
        "  Detail: Failing row contains (grist, null, julie@example.fr, Julie)."
    )
    mocker.patch("lib.query.get_metabase", return_value=mock_api)

    with caplog.at_level(logging.INFO, logger="lib.query"):
        execute_metabase_query(instance="datalake", caller=CallerType.APP, sql="INSERT 1", database_id=2)

    [record] = [r for r in caplog.records if r.message == "metabase.query"]
    span = exporter.get_finished_spans()[0]
    headline = 'ERROR: null value in column "webinar_id" violates not-null constraint'
    assert getattr(record, "query.error.message") == headline
    assert span.attributes["error.message"] == headline
    assert span.status.description == headline


def test_execute_dashboard_storage_query_calls_client(mocker):
    from lib import query as q

    mocker.patch("web.config.DASHBOARD_STORAGE_DB_URL", "postgresql://u:p@db/app")
    client = mocker.patch(
        "lib.query._pg_execute_sql",
        return_value=mocker.MagicMock(columns=["x"], rows=[[1]], row_count=1),
    )

    result = q.execute_dashboard_storage_query(sql="SELECT :x", caller=q.CallerType.AGENT, params={"x": 1})

    assert result.success is True
    assert result.data == {"columns": ["x"], "rows": [[1]], "row_count": 1}
    assert client.call_args.kwargs["source"] == "dashboard_storage"
    assert client.call_args.kwargs["write"] is True
    assert client.call_args.kwargs["params"] == {"x": 1}
    assert client.call_args.kwargs["timeout"] == 60


def test_execute_autometa_tables_query_passes_bound_params(mocker):
    from lib import query as q

    client = mocker.patch(
        "lib.query._pg_execute_sql",
        return_value=mocker.MagicMock(columns=["x"], rows=[[1]], row_count=1),
    )

    result = q.execute_autometa_tables_query(sql="SELECT :x", caller=q.CallerType.AGENT, params={"x": 1})

    assert result.data == {"columns": ["x"], "rows": [[1]], "row_count": 1}
    assert client.call_args.kwargs["source"] == "autometa_tables_db"
    assert client.call_args.kwargs["params"] == {"x": 1}


def test_execute_datadog_query_aggregates_over_the_window(mocker):
    from lib import query as q

    client = mocker.patch("lib.query.DatadogClient", autospec=True)
    client.return_value.__enter__.return_value.aggregate.return_value = [{"by": {"a": 1}, "computes": {"c0": 3}}]

    result = q.execute_datadog_query(
        "service:dora", q.CallerType.APP, days=7, group_by=["@a", {"facet": "@b", "limit": 3}]
    )

    assert result.success is True
    assert result.data == [{"by": {"a": 1}, "computes": {"c0": 3}}]
    assert client.call_args.kwargs == {"timeout": 60}
    aggregate = client.return_value.__enter__.return_value.aggregate
    assert aggregate.call_args.args == ("service:dora", "now-7d", "now")
    assert aggregate.call_args.kwargs == {
        "group_by": [q.by_count("@a"), {"facet": "@b", "limit": 3}],
        "compute": None,
    }


def test_execute_datadog_query_reports_a_client_error_as_a_failed_result(mocker):
    from lib import query as q
    from lib.datadog import DatadogError

    mocker.patch("lib.query.DatadogClient", side_effect=DatadogError("DATADOG_API_KEY / DATADOG_APP_KEY not set"))

    result = q.execute_datadog_query("service:dora", q.CallerType.APP, days=7)

    assert result.success is False
    assert "DATADOG_API_KEY" in result.error


def test_execute_datadog_query_survives_an_unexpected_response_body(mocker):
    from lib import query as q

    client = mocker.patch("lib.query.DatadogClient", autospec=True)
    client.return_value.__enter__.return_value.aggregate.side_effect = KeyError("data")

    result = q.execute_datadog_query("service:dora", q.CallerType.APP, days=7)

    assert result.success is False
    assert "data" in result.error


def test_execute_datadog_query_forwards_compute_and_timeout(mocker):
    from lib import query as q

    client = mocker.patch("lib.query.DatadogClient", autospec=True)
    compute = [{"aggregation": "cardinality", "metric": "@usr.id"}]

    q.execute_datadog_query("service:dora", q.CallerType.APP, days=30, compute=compute, timeout=120)

    assert client.call_args.kwargs == {"timeout": 120}
    aggregate = client.return_value.__enter__.return_value.aggregate
    assert aggregate.call_args.args == ("service:dora", "now-30d", "now")
    assert aggregate.call_args.kwargs == {"group_by": None, "compute": compute}


def test_execute_datadog_query_prefers_an_explicit_window_over_days(mocker):
    from lib import query as q

    client = mocker.patch("lib.query.DatadogClient", autospec=True)

    q.execute_datadog_query("service:dora", q.CallerType.APP, days=90, window=("2026-08-01", "2026-09-01"))

    aggregate = client.return_value.__enter__.return_value.aggregate
    assert aggregate.call_args.args == ("service:dora", "2026-08-01", "2026-09-01")


def test_execute_datadog_count_delegates_to_the_client(mocker):
    from lib import query as q

    client = mocker.patch("lib.query.DatadogClient", autospec=True)
    client.return_value.__enter__.return_value.count.return_value = {"count": 5, "distinct": 2}

    result = q.execute_datadog_count("service:dora", q.CallerType.APP, days=3, distinct="@usr.id")

    assert result.data == {"count": 5, "distinct": 2}
    count = client.return_value.__enter__.return_value.count
    assert count.call_args.args == ("service:dora", "now-3d", "now")
    assert count.call_args.kwargs == {"distinct": "@usr.id"}


def test_execute_datadog_events_samples_the_service_newest_first(mocker):
    from lib import query as q

    client = mocker.patch("lib.query.DatadogClient", autospec=True)
    client.return_value.__enter__.return_value.iter_events.return_value = iter([{"id": 1}, {"id": 2}])

    result = q.execute_datadog_events("dora", q.CallerType.APP, search="status:error OR @a:1", limit=2)

    assert result.data == [{"id": 1}, {"id": 2}]
    iter_events = client.return_value.__enter__.return_value.iter_events
    assert iter_events.call_args.args == ("service:dora (status:error OR @a:1)", "now-7d", "now")
    assert iter_events.call_args.kwargs == {"max_events": 2, "sort": "-timestamp"}


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"service": "*"}, "service"),
        ({"service": "dora*"}, "service"),
        ({"service": ""}, "service"),
        ({"service": None}, "service"),
        ({"service": "dora OR x"}, "service"),
        ({"service": "dora", "search": "a) OR (service:*"}, "parenthèses"),
        ({"service": "dora", "limit": 10_001}, "10000"),
        ({"service": "dora", "limit": None}, "10000"),
    ],
    ids=["wildcard", "prefix", "empty", "none", "operator", "breakout", "over the cap", "not an int"],
)
def test_execute_datadog_events_refuses_an_unconfined_sample_without_querying(mocker, kwargs, message):
    from lib import query as q

    client = mocker.patch("lib.query.DatadogClient", autospec=True)

    result = q.execute_datadog_events(caller=q.CallerType.APP, **kwargs)

    assert (result.success, client.return_value.__enter__.return_value.iter_events.called) == (False, False)
    assert message in result.error


def test_execute_datadog_events_traces_a_refusal_like_any_failure(mocker, caplog):
    from lib import query as q

    mocker.patch("lib.query.DatadogClient", autospec=True)

    with caplog.at_level("INFO", logger="lib.query"):
        q.execute_datadog_events("*", q.CallerType.APP)

    record = next(r for r in caplog.records if r.getMessage() == "datadog.events")
    assert (record.__dict__["query.success"], record.__dict__["datadog.service"]) == (False, "*")


DATADOG_EXECUTORS = [
    ("execute_datadog_query", {}),
    ("execute_datadog_count", {}),
    ("execute_datadog_events", {"service": "dora"}),
]


@pytest.mark.parametrize(("execute", "extra"), DATADOG_EXECUTORS)
def test_datadog_executors_turn_a_non_string_search_into_a_failed_result(mocker, execute, extra):
    from lib import query as q

    mocker.patch("lib.query.DatadogClient", autospec=True)

    result = getattr(q, execute)(search=None, caller=q.CallerType.APP, **extra)

    assert result.success is False
    assert "chaîne" in result.error


@pytest.mark.parametrize(("execute", "extra"), DATADOG_EXECUTORS)
def test_datadog_executors_refuse_a_rolling_window_beyond_retention(execute, extra):
    from lib import query as q

    result = getattr(q, execute)(search="status:error", caller=q.CallerType.APP, days=31, **extra)

    assert result.success is False
    assert "Rétention" in result.error


def test_execute_datadog_query_maps_facets_on_the_explicit_window_path(mocker):
    from lib import query as q

    client = mocker.patch("lib.query.DatadogClient", autospec=True)

    q.execute_datadog_query("service:dora", q.CallerType.APP, group_by=["@a"], window=("2026-08-01", "2026-09-01"))

    aggregate = client.return_value.__enter__.return_value.aggregate
    assert aggregate.call_args.args == ("service:dora", "2026-08-01", "2026-09-01")
    assert aggregate.call_args.kwargs["group_by"] == [q.by_count("@a")]


def test_execute_appli_monrecap_query_calls_client(mocker):
    from lib import query as q

    mocker.patch("web.config.MONRECAP_APPLI_DB_URL", "postgresql://u:p@db/monrecap")
    client = mocker.patch(
        "lib.query._pg_execute_sql",
        return_value=mocker.MagicMock(columns=["x"], rows=[[1]], row_count=1),
    )

    result = q.execute_appli_monrecap_query(sql="SELECT :x", caller=q.CallerType.AGENT, params={"x": 1})

    assert result.success is True
    assert result.data == {"columns": ["x"], "rows": [[1]], "row_count": 1}
    assert client.call_args.kwargs["source"] == "appli_monrecap"
    assert client.call_args.kwargs["write"] is True
    assert client.call_args.kwargs["params"] == {"x": 1}
    assert client.call_args.kwargs["timeout"] == 60


def test_execute_dora_staging_query_calls_client_read_only(mocker):
    from lib import query as q

    mocker.patch("web.config.DORA_STAGING_DB_URL", "postgresql://u:p@db/dora_staging")
    client = mocker.patch(
        "lib.query._pg_execute_sql",
        return_value=mocker.MagicMock(columns=["n"], rows=[[3]], row_count=1),
    )

    result = q.execute_dora_staging_query(sql="SELECT count(*) AS n FROM t", caller=q.CallerType.AGENT)

    assert result.success is True
    assert result.data == {"columns": ["n"], "rows": [[3]], "row_count": 1}
    assert client.call_args.kwargs["source"] == "dora_staging"
    assert "write" not in client.call_args.kwargs


@pytest.mark.parametrize(
    ("setting", "helper"),
    [
        ("DASHBOARD_STORAGE_DB_URL", "execute_dashboard_storage_query"),
        ("DORA_STAGING_DB_URL", "execute_dora_staging_query"),
        ("MONRECAP_APPLI_DB_URL", "execute_appli_monrecap_query"),
    ],
)
def test_query_fails_without_dsn(mocker, setting, helper):
    from lib import query as q

    mocker.patch(f"web.config.{setting}", None)

    result = getattr(q, helper)(sql="SELECT 1", caller=q.CallerType.AGENT)

    assert result.success is False
    assert setting in result.error


@pytest.mark.parametrize("source", ["dashboard_storage", "matometa_db"])
def test_execute_query_routes_dashboard_storage_and_legacy_alias(mocker, source):
    from lib import query as q

    helper = mocker.patch("lib.query.execute_dashboard_storage_query")

    q.execute_query(source=source, instance="", caller=q.CallerType.APP, sql="SELECT 1", params={"a": 1})

    assert helper.call_args.kwargs["sql"] == "SELECT 1"
    assert helper.call_args.kwargs["params"] == {"a": 1}
    assert helper.call_args.kwargs["timeout"] == 60


def test_execute_query_unknown_source_lists_dashboard_storage():
    from lib import query as q

    result = q.execute_query(source="nope", instance="x", caller=q.CallerType.APP)

    assert result.success is False
    assert "dashboard_storage" in result.error


@pytest.mark.parametrize(
    ("error", "invalid_request"),
    [
        (ProgrammingError("SELECT * FROM absente", {}, Exception("relation does not exist")), True),
        (OperationalError("SELECT 1", {}, Exception("server closed the connection")), False),
    ],
)
def test_sql_error_flags_invalid_request_only_when_the_query_is_at_fault(mocker, error, invalid_request):
    from lib import query as q

    mocker.patch("web.config.DASHBOARD_STORAGE_DB_URL", "postgresql://u:p@db/app")
    mocker.patch("lib.query._pg_execute_sql", side_effect=error)

    result = q.execute_dashboard_storage_query(sql="SELECT 1", caller=q.CallerType.APP)

    assert result.success is False
    assert result.invalid_request is invalid_request


def test_execute_query_unknown_source_is_an_invalid_request():
    from lib import query as q

    assert q.execute_query(source="nope", instance="", caller=q.CallerType.APP).invalid_request is True


def test_execute_github_query_reads_a_path_of_an_allowed_repository(mocker):
    from lib import query as q

    api = mocker.patch("lib.query.github.api", return_value=[{"number": 1}])

    result = q.execute_github_query("/repos/betagouv/r/pulls", q.CallerType.APP, params={"state": "closed"})

    assert result.data == [{"number": 1}]
    api.assert_called_once_with("/repos/betagouv/r/pulls", {"state": "closed"}, timeout=30)


@pytest.mark.parametrize(
    "call",
    [
        lambda q: q.execute_github_query("user/repos", q.CallerType.APP),
        lambda q: q.execute_github_query("repos/autre-org/r/pulls", q.CallerType.APP),
        lambda q: q.execute_github_query("repos/gip-inclusion/../../user/repos", q.CallerType.APP),
        lambda q: q.execute_github_file("autre-org/r", "a.py", q.CallerType.APP),
        lambda q: q.execute_github_search("autre-org/r", "x", q.CallerType.APP),
        lambda q: q.execute_github_search("gip-inclusion/r", "x", q.CallerType.APP, ref="--depth=1000"),
    ],
)
def test_github_executors_refuse_a_request_outside_what_they_allow_before_any_call(mocker, call):
    from lib import query as q

    get = mocker.patch("lib.github.httpx.request")
    run = mocker.patch("lib.github.subprocess.run")

    result = call(q)

    assert (result.success, result.invalid_request) == (False, True)
    get.assert_not_called()
    run.assert_not_called()


def test_execute_notion_query_forwards_filter_and_sorts(mocker):
    from lib import query as q

    query_database = mocker.patch("lib.query.notion.query_database", return_value=[{"id": "p1"}])

    result = q.execute_notion_query("db1", q.CallerType.APP, filter={"property": "Statut"}, sorts=[{"property": "D"}])

    assert result.data == [{"id": "p1"}]
    query_database.assert_called_once_with("db1", filter={"property": "Statut"}, sorts=[{"property": "D"}])


def test_execute_tally_query_returns_questions_and_all_submissions(mocker):
    from lib import query as q

    client = mocker.patch("lib.query.TallyClient").return_value.__enter__.return_value
    client.list_questions.return_value = {"questions": [{"id": "q1"}]}
    client.iter_submissions.return_value = iter([{"id": "s1"}, {"id": "s2"}])

    result = q.execute_tally_query("form1", q.CallerType.APP, filter="completed")

    assert result.data == {"questions": [{"id": "q1"}], "submissions": [{"id": "s1"}, {"id": "s2"}]}
    client.iter_submissions.assert_called_once_with("form1", filter="completed")


def test_execute_zendesk_search_returns_tickets_as_dicts(mocker):
    from lib import query as q
    from lib.zendesk import ZendeskTicket

    client = mocker.patch("lib.query.get_zendesk").return_value.__enter__.return_value
    client.search_tickets.return_value = [ZendeskTicket(7, "Sujet", "open", "t", "t", 1, None, [])]

    result = q.execute_zendesk_search("group:emplois", q.CallerType.APP, sort_by="created_at", max_results=10)

    assert result.data == [
        {
            "id": 7,
            "subject": "Sujet",
            "status": "open",
            "created_at": "t",
            "updated_at": "t",
            "requester_id": 1,
            "assignee_id": None,
            "tags": [],
        }
    ]
    client.search_tickets.assert_called_once_with(
        "group:emplois", sort_by="created_at", sort_order=None, max_results=10
    )


@pytest.mark.parametrize(
    ("execute", "patched", "kwargs"),
    [
        ("execute_github_query", "lib.query.github.api", {"path": "repos/gip-inclusion/x"}),
        ("execute_github_file", "lib.query.github.read", {"repo": "gip-inclusion/x", "path": "a.py"}),
        ("execute_github_search", "lib.query.github.clone", {"repo": "gip-inclusion/x", "pattern": "a"}),
        ("execute_notion_query", "lib.query.notion.query_database", {"database_id": "db1"}),
        ("execute_tally_query", "lib.query.TallyClient", {"form_id": "f1"}),
        ("execute_zendesk_search", "lib.query.get_zendesk", {"query": "x"}),
        ("execute_zendesk_view_counts", "lib.query.get_zendesk", {"view_ids": [1]}),
        ("execute_zendesk_view_dates", "lib.query.get_zendesk", {"view_id": 1}),
    ],
)
def test_read_only_api_executors_turn_a_failure_into_a_failed_result(mocker, execute, patched, kwargs):
    from lib import query as q

    mocker.patch(patched, side_effect=RuntimeError("HTTP 503"))

    result = getattr(q, execute)(caller=q.CallerType.APP, **kwargs)

    assert result.success is False
    assert result.error == "HTTP 503"


def test_a_failed_query_is_noted_for_the_cron_runner_first_line_only(mocker, tmp_path):
    failures = tmp_path / "failures"
    mocker.patch.object(query.config, "query_failures_path", return_value=str(failures))

    query.record_query_failure("HTTP 500: boom\nFailing row contains (donnée)")
    query.record_query_failure("HTTP 400: sql")

    assert failures.read_text().splitlines() == ["HTTP 500: boom", "HTTP 400: sql"]


def test_a_query_outside_a_cron_notes_nothing(mocker):
    mocker.patch.object(query.config, "query_failures_path", return_value=None)
    opened = mocker.spy(query.Path, "open")

    query.record_query_failure("HTTP 500: boom")

    assert not opened.called


def test_an_unwritable_failures_file_never_breaks_the_query(mocker, tmp_path):
    mocker.patch.object(query.config, "query_failures_path", return_value=str(tmp_path / "absent" / "failures"))
    warning = mocker.patch.object(query.logger, "warning")

    query.record_query_failure("HTTP 500: boom")

    warning.assert_called_once()
