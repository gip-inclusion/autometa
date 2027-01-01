import copy
import json
import logging
from dataclasses import astuple

import httpx
import pytest

from lib import sources
from lib.masking import MaskedTicket, service
from lib.zendesk import (
    ClientCredentialsAuth,
    TicketResult,
    ZendeskAPI,
    ZendeskError,
    article_id_from_url,
    macro_id_from_url,
    parse_retry_after,
)


def _mock_response(mocker, *, status_code=200, json_data=None, headers=None, url="https://x/api/v2/x"):
    resp = mocker.MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.is_success = 200 <= status_code < 300
    resp.json.return_value = json_data or {}
    resp.headers = headers or {}
    resp.text = "" if json_data else "error body"
    resp.url = url
    return resp


def mask_without_model(zones, requester, staff, deadline):
    """The masking process's own work, without the name model."""
    ticket = {
        "zones": [astuple(zone) for zone in zones],
        "requester": astuple(requester),
        "staff": staff,
        "names": [[] for _ in zones],
    }
    return MaskedTicket(**service.mask(ticket))


def answer_by_path(api, mocker, answers):
    """Plays Zendesk: one answer per path, given as often as it is asked."""

    def request(method, url, params=None, json=None):
        path = url.removeprefix(f"{api.base_url}/")
        return _mock_response(mocker, json_data=copy.deepcopy(answers[path]), url=url)

    return mocker.patch.object(api._client, "request", side_effect=request)


@pytest.fixture
def api(mocker):
    mocker.patch("lib.zendesk.time.sleep")
    mocker.patch("lib.zendesk.mask_ticket", side_effect=mask_without_model)
    return ZendeskAPI(subdomain="emplois", client_id="cid", client_secret="sec")


@pytest.fixture
def api_no_signal(api, mocker):
    mocker.patch("lib.zendesk.emit_api_signal")
    return api


def test_init_builds_base_url_and_oauth(api):
    assert api.base_url == "https://emplois.zendesk.com/api/v2"
    assert api._client.auth.token_url == "https://emplois.zendesk.com/oauth/tokens"
    assert api.instance == "emplois"


def oauth_client(api_statuses, token_status=200, **auth_options):
    """An httpx client on a fake Zendesk: numbered tokens without expires_in, API answers popped from api_statuses."""
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path == "/oauth/tokens":
            issued = sum(c.url.path == "/oauth/tokens" for c in calls)
            return httpx.Response(token_status, json={"access_token": f"t{issued}"})
        return httpx.Response(api_statuses.pop(0), json={})

    auth = ClientCredentialsAuth("https://x.zendesk.com/oauth/tokens", "cid", "sec", **auth_options)
    return httpx.Client(transport=httpx.MockTransport(handler), auth=auth, timeout=5), calls


def test_oauth_fetches_token_once_and_sends_bearer():
    client, calls = oauth_client([200, 200])

    client.get("https://x.zendesk.com/api/v2/a")
    client.get("https://x.zendesk.com/api/v2/b")

    assert [c.url.path for c in calls] == ["/oauth/tokens", "/api/v2/a", "/api/v2/b"]
    assert json.loads(calls[0].content) == {
        "grant_type": "client_credentials",
        "client_id": "cid",
        "client_secret": "sec",
        "scope": "read hc:write macros:write",
        "expires_in": 7200,
    }
    assert calls[2].headers["Authorization"] == "Bearer t1"


@pytest.mark.parametrize(("elapsed", "tokens_issued"), [(7200 - 61, 1), (7200 - 60, 2)])
def test_oauth_renews_the_token_a_minute_before_the_lifetime_it_asked_for(mocker, elapsed, tokens_issued):
    clock = mocker.patch("lib.zendesk.time.monotonic", return_value=1000.0)
    client, calls = oauth_client([200, 200])

    client.get("https://x.zendesk.com/api/v2/a")
    clock.return_value += elapsed
    client.get("https://x.zendesk.com/api/v2/b")

    assert sum(c.url.path == "/oauth/tokens" for c in calls) == tokens_issued
    assert calls[-1].headers["Authorization"] == f"Bearer t{tokens_issued}"


def test_oauth_refetches_token_and_retries_once_on_401():
    client, calls = oauth_client([401, 200])

    response = client.get("https://x.zendesk.com/api/v2/a")

    assert response.status_code == 200
    assert [c.url.path for c in calls] == ["/oauth/tokens", "/api/v2/a", "/oauth/tokens", "/api/v2/a"]
    assert calls[3].headers["Authorization"] == "Bearer t2"


@pytest.mark.parametrize(("auth_options", "seconds"), [({}, 30), ({"timeout": 3}, 3)])
def test_oauth_token_request_carries_its_own_timeout(auth_options, seconds):
    client, calls = oauth_client([200], **auth_options)

    client.get("https://x.zendesk.com/api/v2/a")

    assert calls[0].extensions["timeout"] == httpx.Timeout(seconds).as_dict()


def test_oauth_returns_second_401_without_looping():
    client, calls = oauth_client([401, 401])

    response = client.get("https://x.zendesk.com/api/v2/a")

    assert response.status_code == 401
    assert len(calls) == 4


def test_oauth_token_refusal_raises_zendesk_error():
    client, _ = oauth_client([], token_status=401)

    with pytest.raises(ZendeskError) as exc:
        client.get("https://x.zendesk.com/api/v2/a")

    assert exc.value.status_code == 401


def test_close_releases_underlying_client(api, mocker):
    spy = mocker.spy(api._client, "close")
    api.close()
    assert spy.call_count == 1


def test_context_manager_closes_client(mocker):
    mocker.patch("lib.zendesk.time.sleep")
    with ZendeskAPI(subdomain="x", client_id="c", client_secret="s") as zd:
        spy = mocker.spy(zd._client, "close")
    assert spy.call_count == 1


def test_get_ticket_parses_payload(api_no_signal, mocker):
    payload = {
        "ticket": {
            "id": 42,
            "subject": "Bug",
            "status": "open",
            "created_at": "2026-01-01T10:00:00Z",
            "updated_at": "2026-01-02T10:00:00Z",
            "requester_id": 7,
            "assignee_id": None,
            "tags": ["bug", "emplois"],
        }
    }
    mocker.patch.object(api_no_signal._client, "request", return_value=_mock_response(mocker, json_data=payload))

    ticket = api_no_signal.get_ticket(42)

    assert ticket.id == 42
    assert ticket.subject == "Bug"
    assert ticket.assignee_id is None
    assert ticket.tags == ["bug", "emplois"]


@pytest.mark.parametrize("status", [400, 403, 404, 500, 502])
def test_get_raises_zendesk_error_on_http_error(api_no_signal, mocker, status):
    mocker.patch.object(api_no_signal._client, "request", return_value=_mock_response(mocker, status_code=status))

    with pytest.raises(ZendeskError) as exc:
        api_no_signal.get_ticket(999)
    assert exc.value.status_code == status
    assert "error body" in exc.value.message
    assert exc.value.args
    assert "Zendesk" in str(exc.value)


def test_get_ticket_comments_uses_sideloaded_roles(api_no_signal, mocker):
    payload = {
        "users": [
            {"id": 1, "role": "agent"},
            {"id": 2, "role": "end-user"},
        ],
        "comments": [
            {
                "id": 100,
                "author_id": 2,
                "plain_body": "Hello",
                "html_body": "<p>Hello</p>",
                "public": True,
                "created_at": "2026-01-01T10:00:00Z",
            },
            {
                "id": 101,
                "author_id": 1,
                "plain_body": "Hi back",
                "html_body": "<p>Hi back</p>",
                "public": True,
                "created_at": "2026-01-01T11:00:00Z",
            },
        ],
    }
    answer_by_path(api_no_signal, mocker, {"tickets/42": _ticket_payload(42), "tickets/42/comments": payload})

    comments = api_no_signal.get_ticket_comments(42)

    assert [c.author_role for c in comments] == ["end-user", "agent"]
    assert comments[0].body == "Hello"


def test_get_ticket_comments_unknown_role_stays_none(api_no_signal, mocker):
    """A sideloaded user without a role must NOT default to 'end-user' (would mislabel agents)."""
    payload = {
        "users": [{"id": 1}],
        "comments": [
            {"id": 1, "author_id": 1, "plain_body": "x", "html_body": "", "public": True, "created_at": "t"},
        ],
    }
    answer_by_path(api_no_signal, mocker, {"tickets/42": _ticket_payload(42), "tickets/42/comments": payload})

    comments = api_no_signal.get_ticket_comments(42)

    assert comments[0].author_role is None


def test_first_user_reply_returns_user_after_agent(api_no_signal, mocker):
    """End-user message that comes BEFORE any agent message must be skipped."""
    payload = {
        "users": [
            {"id": 1, "role": "end-user"},
            {"id": 2, "role": "agent"},
        ],
        "comments": [
            {"id": 1, "author_id": 1, "plain_body": "Initial", "html_body": "", "public": True, "created_at": "t1"},
            {"id": 2, "author_id": 2, "plain_body": "Agent", "html_body": "", "public": True, "created_at": "t2"},
            {"id": 3, "author_id": 1, "plain_body": "Clarif", "html_body": "", "public": True, "created_at": "t3"},
        ],
    }
    answer_by_path(api_no_signal, mocker, {"tickets/42": _ticket_payload(42), "tickets/42/comments": payload})

    reply = api_no_signal.first_user_reply(42)

    assert reply is not None
    assert reply.body == "Clarif"


def test_first_user_reply_returns_none_when_no_agent(api_no_signal, mocker):
    payload = {
        "users": [{"id": 1, "role": "end-user"}],
        "comments": [
            {"id": 1, "author_id": 1, "plain_body": "Hello", "html_body": "", "public": True, "created_at": "t1"},
        ],
    }
    answer_by_path(api_no_signal, mocker, {"tickets/42": _ticket_payload(42), "tickets/42/comments": payload})

    assert api_no_signal.first_user_reply(42) is None


def _ticket_payload(tid=1):
    return {
        "ticket": {
            "id": tid,
            "subject": "OK",
            "status": "open",
            "created_at": "t",
            "updated_at": "t",
            "requester_id": 1,
            "assignee_id": None,
            "tags": [],
        }
    }


def _comments_payload():
    return {
        "users": [{"id": 1, "role": "agent"}],
        "comments": [
            {"id": 99, "author_id": 1, "plain_body": "ok", "html_body": "", "public": True, "created_at": "t"},
        ],
    }


def test_iter_tickets_continues_on_per_ticket_error(api_no_signal, mocker):
    responses = [
        _mock_response(mocker, json_data=_ticket_payload(1)),
        _mock_response(mocker, json_data=_comments_payload()),
        _mock_response(mocker, status_code=404),
    ]
    mocker.patch.object(api_no_signal._client, "request", side_effect=responses)

    results = list(api_no_signal.iter_tickets([1, 2]))

    assert isinstance(results[0], TicketResult)
    assert results[0].ticket_id == 1
    assert results[0].ticket.id == 1
    assert results[0].error is None
    assert results[1].ticket_id == 2
    assert results[1].ticket is None
    assert "Zendesk 404" in results[1].error


def test_iter_tickets_with_comments_returns_both(api_no_signal, mocker):
    responses = [
        _mock_response(mocker, json_data=_ticket_payload(1)),
        _mock_response(mocker, json_data=_comments_payload()),
    ]
    mocker.patch.object(api_no_signal._client, "request", side_effect=responses)

    results = list(api_no_signal.iter_tickets([1], with_comments=True))

    assert len(results) == 1
    assert results[0].ticket is not None
    assert results[0].ticket.id == 1
    assert results[0].comments is not None
    assert len(results[0].comments) == 1


def test_get_retries_on_rate_limit(api_no_signal, mocker):
    responses = [
        _mock_response(mocker, status_code=429, headers={"Retry-After": "1"}),
        _mock_response(mocker, json_data=_ticket_payload(1)),
        _mock_response(mocker, json_data=_comments_payload()),
    ]
    mocker.patch.object(api_no_signal._client, "request", side_effect=responses)

    ticket = api_no_signal.get_ticket(1)

    assert ticket.id == 1
    assert api_no_signal._client.request.call_count == 3


def test_get_raises_after_max_429_retries(api_no_signal, mocker):
    """After _MAX_429_RETRIES persistent 429s, the client must give up — no infinite recursion."""
    responses = [_mock_response(mocker, status_code=429, headers={"Retry-After": "1"}) for _ in range(10)]
    mocker.patch.object(api_no_signal._client, "request", side_effect=responses)

    with pytest.raises(ZendeskError) as exc:
        api_no_signal.get_ticket(1)

    assert exc.value.status_code == 429
    assert api_no_signal._client.request.call_count == 4


def test_429_uses_retry_after_value(api_no_signal, mocker):
    sleep = mocker.patch("lib.zendesk.time.sleep")
    responses = [
        _mock_response(mocker, status_code=429, headers={"Retry-After": "7"}),
        _mock_response(mocker, json_data=_ticket_payload(1)),
        _mock_response(mocker, json_data=_comments_payload()),
    ]
    mocker.patch.object(api_no_signal._client, "request", side_effect=responses)

    api_no_signal.get_ticket(1)

    assert any(call.args == (7,) for call in sleep.call_args_list)


@pytest.mark.parametrize(
    "header_value,expected",
    [
        ("30", 30),
        ("0", 0),
        ("-5", 0),
        ("not-a-number", 60),
        (None, 60),
        ("", 60),
        ("Sat, 01 Jan 2026 00:00:00 GMT", 60),
    ],
)
def test_parse_retry_after(header_value, expected):
    assert parse_retry_after(header_value) == expected


def test_get_emits_api_signal_on_success(api, mocker):
    emit = mocker.patch("lib.zendesk.emit_api_signal")
    answer_by_path(api, mocker, {"tickets/1": _ticket_payload(1), "tickets/1/comments": _comments_payload()})

    api.get_ticket(1)

    assert [call.kwargs for call in emit.call_args_list] == [
        {"source": "zendesk", "instance": "emplois", "url": f"https://emplois.zendesk.com/api/v2/{path}"}
        for path in ("tickets/1", "tickets/1/comments")
    ]


def test_get_does_not_emit_signal_on_error(api, mocker):
    emit = mocker.patch("lib.zendesk.emit_api_signal")
    mocker.patch.object(api._client, "request", return_value=_mock_response(mocker, status_code=500))

    with pytest.raises(ZendeskError):
        api.get_ticket(1)

    emit.assert_not_called()


def test_check_auth_returns_user(api_no_signal, mocker):
    payload = {"user": {"id": 1, "role": "agent", "email": "bot@example.com"}}
    mocker.patch.object(api_no_signal._client, "request", return_value=_mock_response(mocker, json_data=payload))

    user = api_no_signal.check_auth()

    assert user["id"] == 1
    assert user["role"] == "agent"


def test_zendesk_error_is_proper_exception():
    err = ZendeskError(404, "Not found")
    assert err.status_code == 404
    assert err.message == "Not found"
    assert str(err) == "Zendesk 404: Not found"
    assert err.args == ("Zendesk 404: Not found",)


def test_get_zendesk_factory_reads_config(mocker):
    mocker.patch.object(
        sources,
        "get_source_config",
        return_value={"subdomain": "emplois", "client_id": "cid", "client_secret": "sec"},
    )
    mocker.patch.object(sources, "get_default_instance", return_value="emplois")

    api = sources.get_zendesk()

    assert isinstance(api, ZendeskAPI)
    assert api.base_url == "https://emplois.zendesk.com/api/v2"
    assert api.instance == "emplois"
    sources.get_source_config.assert_called_once_with("zendesk", None)


def test_get_zendesk_factory_honours_explicit_instance(mocker):
    mocker.patch.object(
        sources,
        "get_source_config",
        return_value={"subdomain": "autre", "client_id": "cid", "client_secret": "sec"},
    )
    default = mocker.patch.object(sources, "get_default_instance")

    api = sources.get_zendesk("autre")

    assert api.instance == "autre"
    assert api.base_url == "https://autre.zendesk.com/api/v2"
    sources.get_source_config.assert_called_once_with("zendesk", "autre")
    default.assert_not_called()


def _search_payload(tickets):
    return {
        "results": [
            {
                "id": t["id"],
                "subject": t.get("subject", "S"),
                "status": t.get("status", "open"),
                "created_at": t.get("created_at", "t"),
                "updated_at": t.get("updated_at", "t"),
                "requester_id": t.get("requester_id", 1),
                "assignee_id": t.get("assignee_id"),
                "tags": t.get("tags", []),
                "result_type": "ticket",
            }
            for t in tickets
        ],
        "count": len(tickets),
        "next_page": None,
    }


def test_search_tickets_appends_type_filter(api_no_signal, mocker):
    get = mocker.patch.object(
        api_no_signal._client,
        "request",
        return_value=_mock_response(mocker, json_data=_search_payload([{"id": 1}, {"id": 2}])),
    )

    results = api_no_signal.search_tickets("status:open tags:bug")

    assert [t.id for t in results] == [1, 2]
    call_params = get.call_args.kwargs["params"]
    assert "type:ticket" in call_params["query"]
    assert "status:open" in call_params["query"]


def test_search_tickets_does_not_double_type_filter(api_no_signal, mocker):
    get = mocker.patch.object(
        api_no_signal._client,
        "request",
        return_value=_mock_response(mocker, json_data=_search_payload([])),
    )
    api_no_signal.search_tickets("type:ticket status:open")
    assert get.call_args.kwargs["params"]["query"].count("type:ticket") == 1


def test_search_tickets_filters_non_ticket_results(api_no_signal, mocker):
    payload = {
        "results": [
            {
                "id": 1,
                "subject": "T",
                "status": "open",
                "created_at": "t",
                "updated_at": "t",
                "requester_id": 1,
                "tags": [],
                "result_type": "ticket",
            },
            {"id": 9, "result_type": "user"},
        ],
        "next_page": None,
    }
    mocker.patch.object(api_no_signal._client, "request", return_value=_mock_response(mocker, json_data=payload))
    results = api_no_signal.search_tickets("foo")
    assert [t.id for t in results] == [1]


def test_search_tickets_honors_max_results(api_no_signal, mocker):
    page = _search_payload([{"id": i} for i in range(1, 6)])
    mocker.patch.object(api_no_signal._client, "request", return_value=_mock_response(mocker, json_data=page))
    results = api_no_signal.search_tickets("foo", max_results=3)
    assert len(results) == 3
    assert [t.id for t in results] == [1, 2, 3]


def test_search_tickets_paginates_until_max(api_no_signal, mocker):
    page1 = {
        "results": [
            {
                "id": i,
                "subject": "S",
                "status": "open",
                "created_at": "t",
                "updated_at": "t",
                "requester_id": 1,
                "tags": [],
                "result_type": "ticket",
            }
            for i in [1, 2, 3]
        ],
        "next_page": "https://emplois.zendesk.com/api/v2/search.json?page=2&query=foo+type%3Aticket",
    }
    page2 = _search_payload([{"id": 4}, {"id": 5}])
    mocker.patch.object(
        api_no_signal._client,
        "request",
        side_effect=[
            _mock_response(mocker, json_data=page1),
            _mock_response(mocker, json_data=page2),
        ],
    )
    results = api_no_signal.search_tickets("foo", max_results=10)
    assert [t.id for t in results] == [1, 2, 3, 4, 5]


def test_count_views_maps_each_view_to_its_ticket_count(api_no_signal, mocker):
    request = mocker.patch.object(
        api_no_signal._client,
        "request",
        return_value=_mock_response(
            mocker, json_data={"view_counts": [{"view_id": 1, "value": 4, "fresh": True}, {"view_id": 2}]}
        ),
    )

    assert api_no_signal.count_views([1, 2]) == {1: 4, 2: 0}
    assert request.call_args.args[1] == "https://emplois.zendesk.com/api/v2/views/count_many"
    assert request.call_args.kwargs["params"] == {"ids": "1,2"}


def test_view_ticket_dates_follows_pages_and_keeps_only_creation_dates(api_no_signal, mocker):
    ticket = {"subject": "NIR 1 85 05 78 006 084 36", "requester_id": 9}
    pages = [
        {
            "tickets": [{**ticket, "created_at": "2026-10-01T08:00:00Z"}],
            "next_page": "https://emplois.zendesk.com/api/v2/views/5/tickets?page=2",
        },
        {"tickets": [{**ticket, "created_at": "2026-10-02T08:00:00Z"}], "next_page": None},
    ]
    request = mocker.patch.object(
        api_no_signal._client,
        "request",
        side_effect=[_mock_response(mocker, json_data=page) for page in pages],
    )

    assert api_no_signal.view_ticket_dates(5) == ["2026-10-01T08:00:00Z", "2026-10-02T08:00:00Z"]
    assert request.call_args.args[1] == "https://emplois.zendesk.com/api/v2/views/5/tickets?page=2"


def test_ticket_metrics_returns_the_ticket_metric(api_no_signal, mocker):
    metric = {"ticket_id": 42, "reopens": 1, "reply_time_in_minutes": {"calendar": 30, "business": 20}}
    request = mocker.patch.object(
        api_no_signal._client, "request", return_value=_mock_response(mocker, json_data={"ticket_metric": metric})
    )

    assert api_no_signal.ticket_metrics(42) == metric
    assert request.call_args.args[1] == "https://emplois.zendesk.com/api/v2/tickets/42/metrics.json"


@pytest.mark.parametrize(
    "method, path, key, params",
    [
        ("list_views", "views/active.json", "views", {"per_page": 100}),
        ("list_groups", "groups.json", "groups", {"per_page": 100}),
        ("list_agents", "users.json", "users", {"per_page": 100, "role[]": ["agent", "admin"]}),
        ("list_ticket_fields", "ticket_fields.json", "ticket_fields", {"per_page": 100}),
        ("list_ticket_forms", "ticket_forms.json", "ticket_forms", {"per_page": 100}),
        ("list_triggers", "triggers.json", "triggers", {"per_page": 100}),
    ],
)
def test_account_listings_follow_every_page(api_no_signal, mocker, method, path, key, params):
    base = api_no_signal.base_url
    pages = [{key: [{"id": 1}], "next_page": f"{base}/{path}?page=2"}, {key: [{"id": 2}], "next_page": None}]
    request = mocker.patch.object(
        api_no_signal._client, "request", side_effect=[_mock_response(mocker, json_data=p) for p in pages]
    )

    assert getattr(api_no_signal, method)() == [{"id": 1}, {"id": 2}]
    first, second = request.call_args_list
    assert (first.args[1], first.kwargs["params"]) == (f"{base}/{path}", params)
    assert (second.args[1], second.kwargs["params"]) == (f"{base}/{path}?page=2", None)


def test_count_tickets_calls_count_endpoint(api_no_signal, mocker):
    get = mocker.patch.object(
        api_no_signal._client,
        "request",
        return_value=_mock_response(mocker, json_data={"count": 42}),
    )
    n = api_no_signal.count_tickets("status:open")
    assert n == 42
    call_url = get.call_args.args[1]
    assert "search/count.json" in call_url
    assert "type:ticket" in get.call_args.kwargs["params"]["query"]


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"sort_by": "created_at"}, {"sort_by": "created_at"}),
        ({"sort_order": "desc"}, {"sort_order": "desc"}),
        (
            {"sort_by": "updated_at", "sort_order": "asc"},
            {"sort_by": "updated_at", "sort_order": "asc"},
        ),
        ({}, {}),
    ],
)
def test_search_tickets_forwards_sort_options(api_no_signal, mocker, kwargs, expected):
    get = mocker.patch.object(
        api_no_signal._client,
        "request",
        return_value=_mock_response(mocker, json_data=_search_payload([])),
    )

    api_no_signal.search_tickets("status:open", **kwargs)

    params = get.call_args.kwargs["params"]
    for key, value in expected.items():
        assert params[key] == value
    for absent in {"sort_by", "sort_order"} - expected.keys():
        assert absent not in params


def test_iter_tickets_logs_progress_every_500(api_no_signal, mocker, caplog):
    mocker.patch.object(api_no_signal, "get_ticket", side_effect=lambda tid: mocker.MagicMock(id=tid))

    with caplog.at_level(logging.INFO, logger="lib.zendesk"):
        list(api_no_signal.iter_tickets(list(range(1, 1001))))

    progress = [r.getMessage() for r in caplog.records if "tickets traités" in r.getMessage()]
    assert progress == ["Zendesk: 500/1000 tickets traités", "Zendesk: 1000/1000 tickets traités"]


def test_search_tickets_does_not_resend_params_on_next_page(api_no_signal, mocker):
    """next_page already carries the query string; re-sending params would duplicate it."""
    page1 = {
        "results": [{**_search_payload([{"id": 1}])["results"][0]}],
        "next_page": "https://emplois.zendesk.com/api/v2/search.json?page=2&query=foo+type%3Aticket",
    }
    get = mocker.patch.object(
        api_no_signal._client,
        "request",
        side_effect=[
            _mock_response(mocker, json_data=page1),
            _mock_response(mocker, json_data=_search_payload([{"id": 2}])),
        ],
    )

    api_no_signal.search_tickets("foo", max_results=10)

    first, second = get.call_args_list
    assert first.kwargs["params"]["query"] == "foo type:ticket"
    # params must be None, not {}: httpx wipes a URL's own query string for either dict or empty dict.
    assert second.kwargs["params"] is None
    assert second.args[1].endswith("search.json?page=2&query=foo+type%3Aticket")


@pytest.mark.parametrize("payload_subject", [None, ""])
def test_ticket_subject_missing_becomes_empty_string(api_no_signal, mocker, payload_subject):
    payload = _ticket_payload(1)
    payload["ticket"]["subject"] = payload_subject
    mocker.patch.object(api_no_signal._client, "request", return_value=_mock_response(mocker, json_data=payload))

    assert api_no_signal.get_ticket(1).subject == ""


# Structurally valid NIR (INSEE key computed, not a real person).
def _nir(body="185057800608"):
    body13 = (body + "0")[:13]
    return f"{body13}{97 - (int(body13) % 97):02d}"


def test_comments_are_redacted_by_default(api_no_signal, mocker):
    payload = {
        "users": [{"id": 1, "role": "agent"}],
        "comments": [
            {
                "id": 1,
                "author_id": 1,
                "plain_body": f"mon NIR {_nir()}",
                "html_body": f"<p>{_nir()}</p>",
                "public": True,
                "created_at": "t",
            }
        ],
    }
    answer_by_path(api_no_signal, mocker, {"tickets/42": _ticket_payload(42), "tickets/42/comments": payload})

    comment = api_no_signal.get_ticket_comments(42)[0]

    assert _nir() not in comment.body
    assert _nir() not in comment.html_body
    assert "n° de sécurité sociale]" in comment.body


def test_ticket_subject_is_redacted_by_default(api_no_signal, mocker):
    payload = _ticket_payload(1)
    payload["ticket"]["subject"] = f"dossier {_nir()}"
    mocker.patch.object(api_no_signal._client, "request", return_value=_mock_response(mocker, json_data=payload))

    assert api_no_signal.get_ticket(1).subject == "dossier [USAGER ? · n° de sécurité sociale]"


def article_payload(article_id=1, title="Titre", body="<p>corps</p>", **extra):
    return {
        "id": article_id,
        "title": title,
        "body": body,
        "section_id": 42,
        "draft": False,
        "updated_at": "2026-09-11T10:00:00Z",
        "html_url": f"https://aide.example/hc/fr/articles/{article_id}-slug",
        "label_names": ["a"],
        **extra,
    }


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://aide.emplois.inclusion.beta.gouv.fr/hc/fr/articles/50749099598481--test-API", 50749099598481),
        ("https://x.zendesk.com/hc/fr/articles/123", 123),
        ("https://x.zendesk.com/knowledge/articles/987/fr?brand_id=1", 987),
    ],
)
def test_article_id_from_url(url, expected):
    assert article_id_from_url(url) == expected


def test_dod_13_article_id_from_url_rejects_other_urls():
    with pytest.raises(ValueError):
        article_id_from_url("https://x.zendesk.com/hc/fr/sections/123")


def test_list_articles_follows_next_page(api_no_signal, mocker):
    base = api_no_signal.base_url
    pages = [
        {"articles": [article_payload(1)], "next_page": f"{base}/help_center/articles.json?page=2&per_page=100"},
        {"articles": [article_payload(2, body=None)], "next_page": None},
    ]
    request = mocker.patch.object(
        api_no_signal._client, "request", side_effect=[_mock_response(mocker, json_data=p) for p in pages]
    )
    articles = api_no_signal.list_articles()
    assert [a.id for a in articles] == [1, 2]
    assert articles[1].body == ""
    assert articles[0].raw == article_payload(1)
    first, second = request.call_args_list
    assert first.kwargs["params"] == {"per_page": 100}
    assert second.args[1].endswith("articles.json?page=2&per_page=100")
    assert second.kwargs["params"] is None


def test_list_articles_scoped_to_section(api_no_signal, mocker):
    request = mocker.patch.object(
        api_no_signal._client, "request", return_value=_mock_response(mocker, json_data={"articles": []})
    )
    api_no_signal.list_articles(section_id=7)
    assert "help_center/sections/7/articles.json" in request.call_args.args[1]


def test_get_article_parses_payload(api_no_signal, mocker):
    mocker.patch.object(
        api_no_signal._client, "request", return_value=_mock_response(mocker, json_data={"article": article_payload(5)})
    )
    article = api_no_signal.get_article(5)
    assert (article.id, article.title, article.section_id, article.label_names) == (5, "Titre", 42, ["a"])


def test_search_articles_caps_results(api_no_signal, mocker):
    payload = {"results": [article_payload(i) for i in range(5)], "next_page": None}
    request = mocker.patch.object(
        api_no_signal._client, "request", return_value=_mock_response(mocker, json_data=payload)
    )
    assert len(api_no_signal.search_articles("pass IAE", max_results=2)) == 2
    assert request.call_args.kwargs["params"]["query"] == "pass IAE"


def test_update_article_content_returns_stored_translation_from_the_put_alone(api_no_signal, mocker):
    translation = {"title": "T", "body": "<p>stocké</p>", "updated_at": "2026-09-15T18:53:41Z", "locale": "fr"}
    request = mocker.patch.object(
        api_no_signal._client, "request", return_value=_mock_response(mocker, json_data={"translation": translation})
    )
    stored = api_no_signal.update_article_content(5, "T", "<p>b</p>")
    method, url = request.call_args.args
    assert (method, url.endswith("help_center/articles/5/translations/fr.json")) == ("PUT", True)
    assert request.call_args.kwargs["json"] == {"translation": {"title": "T", "body": "<p>b</p>"}}
    assert request.call_count == 1
    assert stored == {"title": "T", "body": "<p>stocké</p>", "updated_at": "2026-09-15T18:53:41Z"}


def test_dod_8_update_article_sends_metadata_fields(api_no_signal, mocker):
    request = mocker.patch.object(
        api_no_signal._client,
        "request",
        return_value=_mock_response(mocker, json_data={"article": article_payload(5, section_id=9)}),
    )
    article = api_no_signal.update_article(5, section_id=9, label_names=["x"])
    assert request.call_args.args[0] == "PUT"
    assert request.call_args.kwargs["json"] == {"article": {"section_id": 9, "label_names": ["x"]}}
    assert article.section_id == 9


def test_dod_8_create_article_defaults_to_draft_and_first_permission_group(api_no_signal, mocker):
    request = mocker.patch.object(
        api_no_signal._client,
        "request",
        side_effect=[
            _mock_response(mocker, json_data={"permission_groups": [{"id": 77}]}),
            _mock_response(mocker, json_data={"article": article_payload(9, draft=True)}),
        ],
    )
    article = api_no_signal.create_article(42, "T", "<p>b</p>")
    create = request.call_args_list[1]
    assert create.args[0] == "POST"
    assert create.args[1].endswith("help_center/sections/42/articles.json")
    assert create.kwargs["json"]["article"] == {
        "title": "T",
        "body": "<p>b</p>",
        "locale": "fr",
        "draft": True,
        "permission_group_id": 77,
        "user_segment_id": None,
    }
    assert article.draft is True


def test_create_article_with_explicit_permission_group_skips_lookup(api_no_signal, mocker):
    request = mocker.patch.object(
        api_no_signal._client, "request", return_value=_mock_response(mocker, json_data={"article": article_payload(9)})
    )
    api_no_signal.create_article(42, "T", "b", draft=False, permission_group_id=3, user_segment_id=4)
    assert request.call_count == 1
    sent = request.call_args.kwargs["json"]["article"]
    assert (sent["draft"], sent["permission_group_id"], sent["user_segment_id"]) == (False, 3, 4)


@pytest.mark.parametrize(
    "method, args, path, key",
    [
        ("create_section", (12, "Nom"), "help_center/categories/12/sections.json", "section"),
        ("create_category", ("Nom",), "help_center/categories.json", "category"),
    ],
)
def test_dod_8_create_section_and_category(api_no_signal, mocker, method, args, path, key):
    request = mocker.patch.object(
        api_no_signal._client, "request", return_value=_mock_response(mocker, json_data={key: {"id": 1, "name": "Nom"}})
    )
    assert getattr(api_no_signal, method)(*args) == {"id": 1, "name": "Nom"}
    assert request.call_args.args[0] == "POST"
    assert request.call_args.args[1].endswith(path)
    assert request.call_args.kwargs["json"][key]["name"] == "Nom"


def test_empty_response_body_yields_empty_dict(api_no_signal, mocker):
    resp = _mock_response(mocker, status_code=204)
    resp.content = b""
    mocker.patch.object(api_no_signal._client, "request", return_value=resp)
    assert api_no_signal._request("DELETE", "help_center/articles/1.json") == {}


def macro_payload(macro_id=1, title="Candidat::Relance", **extra):
    return {
        "url": f"https://emplois.zendesk.com/api/v2/macros/{macro_id}.json",
        "id": macro_id,
        "title": title,
        "active": True,
        "updated_at": "2026-10-02T10:00:00Z",
        "description": None,
        "actions": [{"field": "comment_value_html", "value": "<p>Bonjour</p>"}],
        "restriction": None,
        **extra,
    }


def test_dod_1_list_macros_reads_every_page_with_thirty_day_usage(api_no_signal, mocker):
    base = api_no_signal.base_url
    pages = [
        {"macros": [macro_payload(1, usage_30d=7)], "next_page": f"{base}/macros.json?include=usage_30d&page=2"},
        {"macros": [macro_payload(2, active=False)], "next_page": None},
    ]
    request = mocker.patch.object(
        api_no_signal._client, "request", side_effect=[_mock_response(mocker, json_data=p) for p in pages]
    )

    macros = api_no_signal.list_macros()

    assert [(m.id, m.active, m.usage_30d) for m in macros] == [(1, True, 7), (2, False, None)]
    assert request.call_args_list[0].kwargs["params"] == {"per_page": 100, "include": "usage_30d"}
    assert request.call_args_list[1].args[1].endswith("macros.json?include=usage_30d&page=2")


def test_get_macro_parses_payload_with_admin_url(api_no_signal, mocker):
    payload = macro_payload(5, restriction={"type": "Group", "id": 3, "ids": [3]})
    request = mocker.patch.object(
        api_no_signal._client, "request", return_value=_mock_response(mocker, json_data={"macro": payload})
    )
    macro = api_no_signal.get_macro(5)
    assert request.call_args.kwargs["params"] == {"include": "usage_30d"}
    assert (macro.id, macro.title, macro.description, macro.restriction, macro.raw) == (
        5,
        "Candidat::Relance",
        "",
        {"type": "Group", "id": 3, "ids": [3]},
        payload,
    )
    assert macro.html_url == "https://emplois.zendesk.com/admin/workspaces/agent-workspace/macros/5"


def test_update_macro_sends_fields_and_returns_the_stored_macro(api_no_signal, mocker):
    request = mocker.patch.object(
        api_no_signal._client,
        "request",
        return_value=_mock_response(mocker, json_data={"macro": macro_payload(5, active=False)}),
    )
    macro = api_no_signal.update_macro(5, active=False, title="T")
    assert (request.call_args.args[0], request.call_args.args[1].endswith("macros/5.json")) == ("PUT", True)
    assert request.call_args.kwargs["json"] == {"macro": {"active": False, "title": "T"}}
    assert macro.active is False


def test_dod_10_create_macro_is_always_inactive(api_no_signal, mocker):
    request = mocker.patch.object(
        api_no_signal._client,
        "request",
        return_value=_mock_response(mocker, json_data={"macro": macro_payload(9, active=False)}),
    )
    actions = [{"field": "comment_value_html", "value": "<p>Bonjour</p>"}]

    macro = api_no_signal.create_macro("Candidat::Nouvelle", actions)

    assert (request.call_args.args[0], request.call_args.args[1].endswith("/macros.json")) == ("POST", True)
    assert request.call_args.kwargs["json"] == {
        "macro": {"title": "Candidat::Nouvelle", "actions": actions, "description": "", "active": False}
    }
    assert macro.active is False


@pytest.mark.parametrize(
    "ref, expected",
    [
        (
            "https://plateforme-inclusion.zendesk.com/admin/workspaces/agent-workspace/macros/44386173005457",
            44386173005457,
        ),
        ("https://x.zendesk.com/api/v2/macros/123.json", 123),
        ("44386173005457", 44386173005457),
        (987, 987),
    ],
)
def test_dod_13_macro_id_from_url(ref, expected):
    assert macro_id_from_url(ref) == expected


@pytest.mark.parametrize(
    "ref",
    [
        "https://aide.emplois.inclusion.beta.gouv.fr/hc/fr/articles/50749099598481",
        "https://x.zendesk.com/agent/tickets/12",
    ],
)
def test_dod_13_macro_id_from_url_rejects_other_urls(ref):
    with pytest.raises(ValueError):
        macro_id_from_url(ref)


def test_dod_13_unknown_or_deleted_macro_raises_404(api_no_signal, mocker):
    mocker.patch.object(api_no_signal._client, "request", return_value=_mock_response(mocker, status_code=404))
    with pytest.raises(ZendeskError) as exc:
        api_no_signal.get_macro(1)
    assert exc.value.status_code == 404


@pytest.mark.parametrize(
    "status, payload, expected",
    [(200, {"group": {"id": 3, "name": "Support"}}, {"id": 3, "name": "Support"}), (404, None, None)],
    ids=["found", "deleted"],
)
def test_dod_2_lookup_returns_the_object_or_none_once_deleted(api_no_signal, mocker, status, payload, expected):
    request = mocker.patch.object(
        api_no_signal._client, "request", return_value=_mock_response(mocker, status_code=status, json_data=payload)
    )
    assert api_no_signal.lookup("groups", 3) == expected
    assert request.call_args.args[1].endswith("groups/3.json")


@pytest.mark.parametrize(("role", "found"), [("agent", True), ("admin", True), ("end-user", False)])
def test_lookup_never_returns_an_end_user(api_no_signal, mocker, role, found):
    user = {"id": 7, "name": "Camille", "email": "camille@example.org", "role": role}
    mocker.patch.object(
        api_no_signal._client, "request", return_value=_mock_response(mocker, status_code=200, json_data={"user": user})
    )

    assert api_no_signal.lookup("users", 7) == (user if found else None)


def test_lookup_reraises_other_errors(api_no_signal, mocker):
    mocker.patch.object(api_no_signal._client, "request", return_value=_mock_response(mocker, status_code=500))
    with pytest.raises(ZendeskError):
        api_no_signal.lookup("groups", 3)
