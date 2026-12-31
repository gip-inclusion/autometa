"""Zendesk API client — support Emplois de l'Inclusion."""

import logging
import re
import time
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Iterator, Optional

import httpx

from . import zendesk_privacy as privacy
from .api_signals import emit_api_signal
from .masking import MaskedTicket, MaskingUnavailable, OutOfTime, Requester, TicketNotMasked, Zone, mask_ticket
from .masking.client import PATIENCE_SEC

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 30
# Zendesk Suite Professional plan limit. Lower tiers (Team: 200, Growth: 400)
# will hit 429 more often — handled by the bounded retry loop below.
_RATE_LIMIT_PER_MIN = 700
_MIN_DELAY = 60.0 / _RATE_LIMIT_PER_MIN
_MAX_429_RETRIES = 3
# Why: tokens are never revoked, so their lifetime bounds how long an orphaned one, or one issued before a secret
# rotation, stays usable (Zendesk accepts 300 s to 2 days).
TOKEN_LIFETIME_SEC = 2 * 3600
# Why: a search reads up to 1,000 tickets; without their messages, masking them takes seconds. The form stays, reduced
# to what says who the requester is.
SEARCH_KEYS = (
    "id",
    "subject",
    "status",
    "created_at",
    "updated_at",
    "requester_id",
    "assignee_id",
    "tags",
    "custom_fields",
    "result_type",
)


@dataclass
class ZendeskComment:
    id: int
    ticket_id: int
    body: str
    html_body: str
    public: bool
    author_id: int
    created_at: str
    author_role: Optional[str] = None


@dataclass
class ZendeskTicket:
    id: int
    subject: str
    status: str
    created_at: str
    updated_at: str
    requester_id: int
    assignee_id: Optional[int]
    tags: list[str] = field(default_factory=list)


@dataclass
class Article:
    id: int
    title: str
    body: str
    section_id: int
    draft: bool
    updated_at: str
    html_url: str
    label_names: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict, repr=False)


def article_from_payload(data: dict) -> Article:
    return Article(
        id=data["id"],
        title=data.get("title") or "",
        body=data.get("body") or "",
        section_id=data["section_id"],
        draft=data.get("draft", False),
        updated_at=data["updated_at"],
        html_url=data.get("html_url") or "",
        label_names=data.get("label_names", []),
        raw=data,
    )


def article_id_from_url(url: str) -> int:
    """Extract the article id from a Help Center URL such as .../hc/fr/articles/123456-slug."""
    match = re.search(r"/articles/(\d+)", url)
    if not match:
        raise ValueError(f"no article id in {url}")
    return int(match.group(1))


@dataclass
class Macro:
    id: int
    title: str
    description: str
    active: bool
    actions: list[dict]
    updated_at: str
    html_url: str
    restriction: Optional[dict] = None
    usage_30d: Optional[int] = None
    raw: dict = field(default_factory=dict, repr=False)


def macro_from_payload(data: dict) -> Macro:
    return Macro(
        id=data["id"],
        title=data.get("title") or "",
        description=data.get("description") or "",
        active=data.get("active", True),
        actions=data.get("actions", []),
        updated_at=data["updated_at"],
        html_url=re.sub(
            r"/api/v2/macros/(\d+)\.json$", r"/admin/workspaces/agent-workspace/macros/\1", data.get("url") or ""
        ),
        restriction=data.get("restriction"),
        usage_30d=data.get("usage_30d"),
        raw=data,
    )


def macro_id_from_url(ref: str | int) -> int:
    """Macro id from an admin or API URL such as .../macros/123, or from a bare id."""
    match = re.fullmatch(r"\s*(\d+)\s*", str(ref)) or re.search(r"/macros/(\d+)", str(ref))
    if not match:
        raise ValueError(f"no macro id in {ref}")
    return int(match.group(1))


@dataclass
class TicketResult:
    ticket_id: int
    ticket: Optional[ZendeskTicket] = None
    comments: Optional[list[ZendeskComment]] = None
    error: Optional[str] = None


def ticket_from_payload(data: dict) -> ZendeskTicket:
    return ZendeskTicket(
        id=data["id"],
        subject=data.get("subject") or "",
        status=data["status"],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
        requester_id=data["requester_id"],
        assignee_id=data.get("assignee_id"),
        tags=data.get("tags", []),
    )


def ticket_query(query: str) -> str:
    return query if "type:ticket" in query else f"{query} type:ticket".strip()


class ZendeskError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(f"Zendesk {status_code}: {message}")


class TicketWithheld(ZendeskError):
    """The users of a ticket could not be masked, so none of its text is given."""

    def __init__(self, refusal: MaskingUnavailable) -> None:
        super().__init__(503, "masquage indisponible")
        self.refusal = refusal

    def __str__(self) -> str:
        if isinstance(self.refusal, OutOfTime):
            return (
                "Ticket non transmis : le temps a manqué pour masquer ses usagers. Réessayer plus tard ; si cela se "
                "répète, il est trop long : le lire dans Zendesk."
            )
        if isinstance(self.refusal, TicketNotMasked):
            return (
                f"Ticket non transmis : ses usagers n'ont pas pu être masqués ({self.refusal}). "
                "Réessayer n'y changera rien : lire le ticket dans Zendesk."
            )
        return (
            "Ticket non transmis : le masquage des usagers est indisponible. Réessayer dans quelques minutes ; "
            f"si cela dure, lire le ticket dans Zendesk et prévenir l'équipe Autometa. Cause : {self.refusal}."
        )


def parse_retry_after(value: Optional[str], default: int = 60) -> int:
    """Parse a Retry-After header value in seconds. HTTP-date format falls back to default."""
    if not value:
        return default
    try:
        return max(0, int(value))
    except ValueError:
        return default


class ClientCredentialsAuth(httpx.Auth):
    """Bearer token from Zendesk's OAuth client_credentials grant, fetched again on expiry or 401."""

    requires_response_body = True

    def __init__(self, token_url: str, client_id: str, client_secret: str, timeout: float = _DEFAULT_TIMEOUT) -> None:
        self.token_url = token_url
        self.client_id = client_id
        self.client_secret = client_secret
        self.timeout = timeout
        self.token: Optional[str] = None
        self.expires_at = 0.0

    def auth_flow(self, request: httpx.Request) -> Iterator[httpx.Request]:
        if time.monotonic() >= self.expires_at:
            yield from self.fetch_token()
        request.headers["Authorization"] = f"Bearer {self.token}"
        response = yield request
        if response.status_code == 401:
            yield from self.fetch_token()
            request.headers["Authorization"] = f"Bearer {self.token}"
            yield request

    def fetch_token(self) -> Iterator[httpx.Request]:
        payload = {
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "scope": "read hc:write macros:write",
            "expires_in": TOKEN_LIFETIME_SEC,
        }
        # Why: httpx applies the client timeout only to the request it was sent, not to those auth_flow yields.
        timeout = httpx.Timeout(self.timeout).as_dict()
        response = yield httpx.Request("POST", self.token_url, json=payload, extensions={"timeout": timeout})
        if not response.is_success:
            raise ZendeskError(response.status_code, response.text[:200])
        self.token = response.json()["access_token"]
        # Why: renew a minute early so a token never expires between the check and the request.
        self.expires_at = time.monotonic() + TOKEN_LIFETIME_SEC - 60


class ZendeskAPI:
    """Zendesk REST API client with built-in rate limiting: tickets read-only, Guide and macros read-write."""

    def __init__(
        self,
        subdomain: str,
        client_id: str,
        client_secret: str,
        instance: str = "emplois",
    ) -> None:
        self.base_url = f"https://{subdomain}.zendesk.com/api/v2"
        self.instance = instance
        self._client = httpx.Client(
            transport=httpx.HTTPTransport(retries=2),
            auth=ClientCredentialsAuth(f"https://{subdomain}.zendesk.com/oauth/tokens", client_id, client_secret),
            headers={"Accept": "application/json"},
            timeout=_DEFAULT_TIMEOUT,
        )
        self._last_call: float = 0.0
        self._last_ticket: Optional[tuple[int, float, dict]] = None
        self._masking_down: Optional[tuple[float, str]] = None

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _mask(self, deadline: float, zones: list[Zone], requester: Requester, staff: list[str]) -> MaskedTicket:
        # Why: an outage can take a minute to be sure of; a loop over tickets must neither wait for each, nor lose
        # those that come after the repair.
        if self._masking_down and time.monotonic() < self._masking_down[0]:
            raise MaskingUnavailable(self._masking_down[1])
        try:
            return mask_ticket(zones, requester, staff, deadline)
        except MaskingUnavailable as refusal:
            logger.error("Zendesk: users not masked, text withheld (%s)", refusal)
            if not isinstance(refusal, TicketNotMasked):
                self._masking_down = (time.monotonic() + 30, str(refusal))
            raise

    def _get(self, path: str, params: Optional[dict] = None) -> Any:
        return self._request("GET", path, params=params)

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[dict] = None,
        json: Optional[dict] = None,
        only: tuple[str, ...] = (),
        deadline: Optional[float] = None,
    ) -> Any:
        """Any Zendesk answer, its users masked before the deadline; `only` first reduces its rows to these keys."""
        payload = self._send(method, path, params, json)
        # Why: a side-load can bring people with any answer.
        if privacy.is_clear(path) and "users" not in payload:
            return payload
        if only:
            return self._mask_answer(privacy.keep_only(payload, only), deadline)
        ticket_id = privacy.whole_ticket_id(path)
        if ticket_id and method == "GET":
            whole = self._whole_ticket(ticket_id)
            answer = {key: value for key, value in payload.items() if key not in whole}
            comments = {comment["id"]: comment for comment in whole["comments"]}
            known = {
                "ticket": whole["ticket"],
                "users": whole["users"],
                "comments": [comments[c["id"]] for c in payload.get("comments", []) if c["id"] in comments],
            }
            return {**self._mask_answer(answer), **{key: known[key] for key in whole if key in payload}}
        return self._mask_answer(payload, deadline)

    def _mask_answer(self, payload: dict, deadline: Optional[float] = None) -> dict:
        try:
            return privacy.mask_answer(payload, partial(self._mask, deadline or time.monotonic() + PATIENCE_SEC))
        except MaskingUnavailable as refusal:
            raise TicketWithheld(refusal) from None

    def _whole_ticket(self, ticket_id: int) -> dict:
        """A ticket, all its comments and its people, read together: only the whole says who is who."""
        # Why: get_ticket then get_ticket_comments is one reading, and its labels must be the same.
        if self._last_ticket and self._last_ticket[0] == ticket_id and time.monotonic() - self._last_ticket[1] < 60:
            return self._last_ticket[2]
        answer = self._send("GET", f"tickets/{ticket_id}", {"include": "users"})
        users = {user["id"]: user for user in answer.get("users", [])}
        comments: list[dict] = []
        path, params = f"tickets/{ticket_id}/comments", {"sort_order": "asc", "include": "users", "per_page": 100}
        while path:
            page = self._send("GET", path, params)
            comments += page.get("comments", [])
            users |= {user["id"]: user for user in page.get("users", [])}
            path, params = (page.get("next_page") or "").replace(f"{self.base_url}/", ""), None
        try:
            mask = partial(self._mask, time.monotonic() + PATIENCE_SEC)
            whole = privacy.mask_whole(answer["ticket"], comments, list(users.values()), mask)
        except MaskingUnavailable as refusal:
            raise TicketWithheld(refusal) from None
        self._last_ticket = (ticket_id, time.monotonic(), whole)
        return whole

    def _send(self, method: str, path: str, params: Optional[dict] = None, json: Optional[dict] = None) -> dict:
        """Zendesk's own answer, users included: only the methods that mask or reduce it may read it."""
        url = f"{self.base_url}/{path.lstrip('/')}"
        response: Optional[httpx.Response] = None
        for attempt in range(_MAX_429_RETRIES + 1):
            elapsed = time.monotonic() - self._last_call
            if elapsed < _MIN_DELAY:
                time.sleep(_MIN_DELAY - elapsed)
            # Why: httpx replaces a URL's own query string when params is passed, even empty —
            # next_page URLs already carry theirs, so params must stay None there.
            response = self._client.request(method, url, params=params, json=json)
            self._last_call = time.monotonic()
            if response.status_code != 429:
                break
            if attempt == _MAX_429_RETRIES:
                raise ZendeskError(429, f"rate limited after {_MAX_429_RETRIES} retries")
            retry_after = parse_retry_after(response.headers.get("Retry-After"))
            logger.warning("Zendesk rate-limited, sleeping %ss", retry_after)
            time.sleep(retry_after)
        if not response.is_success:
            raise ZendeskError(response.status_code, response.text[:200])
        emit_api_signal(source="zendesk", instance=self.instance, url=str(response.url))
        try:
            return response.json() if response.content else {}
        except ValueError:
            # Why: the decoding error carries the whole answer, which a trace would then hold.
            raise ZendeskError(response.status_code, "réponse illisible") from None

    def _iter_pages(
        self, path: str, key: str, params: Optional[dict] = None, only: tuple[str, ...] = ()
    ) -> Iterator[dict]:
        """Yield every item of a paginated listing, following next_page."""
        params = {"per_page": 100, **(params or {})}
        # Why: a listing is one answer to its reader, however many pages it takes.
        deadline = time.monotonic() + PATIENCE_SEC
        while path:
            data = self._request("GET", path, params=params, only=only, deadline=deadline)
            yield from data.get(key, [])
            next_page = data.get("next_page")
            path = next_page.replace(f"{self.base_url}/", "") if next_page else ""
            params = None

    def get_ticket(self, ticket_id: int) -> ZendeskTicket:
        return ticket_from_payload(self._whole_ticket(ticket_id)["ticket"])

    def get_ticket_comments(self, ticket_id: int) -> list[ZendeskComment]:
        """Every comment of a ticket, oldest first."""
        whole = self._whole_ticket(ticket_id)
        roles = {user["id"]: user.get("role") for user in whole["users"]}
        return [
            ZendeskComment(
                id=comment["id"],
                ticket_id=ticket_id,
                body=comment.get("plain_body") or comment.get("body") or "",
                html_body=comment.get("html_body") or "",
                public=comment.get("public", True),
                author_id=comment["author_id"],
                created_at=comment["created_at"],
                author_role=roles.get(comment["author_id"]),
            )
            for comment in whole["comments"]
        ]

    def first_user_reply(self, ticket_id: int) -> Optional[ZendeskComment]:
        """First end-user comment after the first agent comment (the 'clarification')."""
        comments = self.get_ticket_comments(ticket_id)
        agent_seen = False
        for c in comments:
            if c.author_role in ("agent", "admin"):
                agent_seen = True
            elif agent_seen and c.author_role == "end-user":
                return c
        return None

    def clearance_request(self, ticket_id: int) -> Optional[privacy.ClearanceRequest]:
        """The organisation, declared type and document of a clearance to check; None for any other ticket."""
        ticket = self._send("GET", f"tickets/{ticket_id}")["ticket"]
        first = self._send(
            "GET", f"tickets/{ticket_id}/comments", {"sort_order": "asc", "include": "users", "per_page": 1}
        )
        return privacy.clearance_request(ticket, first.get("comments", []), first.get("users", []))

    def iter_tickets(
        self,
        ticket_ids: list[int],
        with_comments: bool = False,
    ) -> Iterator[TicketResult]:
        """Yield TicketResult per id, two API calls each; logs progress every 500."""
        total = len(ticket_ids)
        for i, tid in enumerate(ticket_ids, 1):
            result = TicketResult(ticket_id=tid)
            try:
                result.ticket = self.get_ticket(tid)
                if with_comments:
                    result.comments = self.get_ticket_comments(tid)
            except ZendeskError as exc:
                logger.warning("Ticket %s skipped: %s", tid, exc)
                result.error = str(exc)
            yield result
            if i % 500 == 0:
                logger.info("Zendesk: %d/%d tickets traités", i, total)

    def search_tickets(
        self,
        query: str,
        sort_by: Optional[str] = None,
        sort_order: Optional[str] = None,
        max_results: int = 100,
    ) -> list[ZendeskTicket]:
        """Search tickets via Zendesk Search API.

        `query` is the Zendesk search syntax (e.g. `status:open tags:bug created>2026-01-01`).
        `type:ticket` is appended automatically. Server caps results at 1000.
        """
        params: dict[str, Any] | None = {"query": ticket_query(query), "per_page": 100, "include": "tickets(users)"}
        if sort_by:
            params["sort_by"] = sort_by
        if sort_order:
            params["sort_order"] = sort_order

        results: list[ZendeskTicket] = []
        path = "search.json"
        deadline = time.monotonic() + PATIENCE_SEC
        while path and len(results) < max_results:
            data = self._request("GET", path, params=params, only=SEARCH_KEYS, deadline=deadline)
            for t in data.get("results", []):
                if len(results) >= max_results:
                    break
                if t.get("result_type") and t["result_type"] != "ticket":
                    continue
                results.append(ticket_from_payload(t))
            next_page = data.get("next_page")
            if not next_page or len(results) >= max_results:
                break
            path = next_page.replace(f"{self.base_url}/", "")
            params = None
        return results

    def count_tickets(self, query: str) -> int:
        """Return the count of tickets matching the query (server-side, no pagination cost)."""
        data = self._get("search/count.json", {"query": ticket_query(query)})
        return int(data.get("count", 0))

    def ticket_metrics(self, ticket_id: int) -> dict:
        """Reply, resolution and wait times of a ticket, with its reopens and replies."""
        return self._get(f"tickets/{ticket_id}/metrics.json")["ticket_metric"]

    def list_views(self) -> list[dict]:
        """Active views with their conditions; count_views gives how many tickets each holds."""
        return list(self._iter_pages("views/active.json", "views"))

    def count_views(self, view_ids: list[int]) -> dict[int, int]:
        """Number of tickets in each view, by view id."""
        data = self._get("views/count_many", {"ids": ",".join(str(view_id) for view_id in view_ids)})
        return {count["view_id"]: count.get("value", 0) for count in data.get("view_counts", [])}

    def view_ticket_dates(self, view_id: int) -> list[str]:
        """Creation date of every ticket in a view, nothing else."""
        return [
            ticket["created_at"]
            for ticket in self._iter_pages(f"views/{view_id}/tickets", "tickets", only=("created_at",))
        ]

    def check_auth(self) -> dict[str, Any]:
        """Verify credentials. Returns current user info."""
        return self._get("users/me")["user"]

    def list_articles(self, section_id: Optional[int] = None) -> list[Article]:
        """Every Help Center article with its full body — three requests for the whole base."""
        path = f"help_center/sections/{section_id}/articles.json" if section_id else "help_center/articles.json"
        return [article_from_payload(a) for a in self._iter_pages(path, "articles")]

    def get_article(self, article_id: int) -> Article:
        return article_from_payload(self._get(f"help_center/articles/{article_id}.json")["article"])

    def search_articles(self, query: str, max_results: int = 100) -> list[Article]:
        """Zendesk full-text search (stemmed, ranked) — for topics, not exact strings."""
        results = []
        for a in self._iter_pages("help_center/articles/search.json", "results", {"query": query}):
            if len(results) >= max_results:
                break
            results.append(article_from_payload(a))
        return results

    def list_sections(self) -> list[dict]:
        return list(self._iter_pages("help_center/sections.json", "sections"))

    def list_categories(self) -> list[dict]:
        return list(self._iter_pages("help_center/categories.json", "categories"))

    def update_article_content(self, article_id: int, title: str, body: str, locale: str = "fr") -> dict:
        """Rewrite an article's title and body; returns title, body and updated_at exactly as Zendesk stored them."""
        data = self._request(
            "PUT",
            f"help_center/articles/{article_id}/translations/{locale}.json",
            json={"translation": {"title": title, "body": body}},
        )
        return {k: data["translation"][k] for k in ("title", "body", "updated_at")}

    def update_article(self, article_id: int, **fields: Any) -> Article:
        """Update article metadata (section_id, label_names, draft, position, ...)."""
        data = self._request("PUT", f"help_center/articles/{article_id}.json", json={"article": fields})
        return article_from_payload(data["article"])

    def create_article(
        self,
        section_id: int,
        title: str,
        body: str,
        draft: bool = True,
        locale: str = "fr",
        permission_group_id: Optional[int] = None,
        user_segment_id: Optional[int] = None,
    ) -> Article:
        """Create an article, as a draft unless told otherwise. permission_group_id defaults to the first group."""
        if permission_group_id is None:
            permission_group_id = self._get("guide/permission_groups.json")["permission_groups"][0]["id"]
        article = {
            "title": title,
            "body": body,
            "locale": locale,
            "draft": draft,
            "permission_group_id": permission_group_id,
            "user_segment_id": user_segment_id,
        }
        data = self._request("POST", f"help_center/sections/{section_id}/articles.json", json={"article": article})
        return article_from_payload(data["article"])

    def create_section(self, category_id: int, name: str, description: str = "", locale: str = "fr") -> dict:
        section = {"name": name, "description": description, "locale": locale}
        return self._request("POST", f"help_center/categories/{category_id}/sections.json", json={"section": section})[
            "section"
        ]

    def create_category(self, name: str, description: str = "", locale: str = "fr") -> dict:
        category = {"name": name, "description": description, "locale": locale}
        return self._request("POST", "help_center/categories.json", json={"category": category})["category"]

    def list_macros(self) -> list[Macro]:
        """Every macro, active or not, with its 30-day usage count — four requests for the whole account."""
        return [macro_from_payload(m) for m in self._iter_pages("macros.json", "macros", {"include": "usage_30d"})]

    def get_macro(self, macro_id: int) -> Macro:
        return macro_from_payload(self._get(f"macros/{macro_id}.json", {"include": "usage_30d"})["macro"])

    def update_macro(self, macro_id: int, **fields: Any) -> Macro:
        """Rewrite macro fields (title, description, active, actions — the whole list); returns the stored macro."""
        return macro_from_payload(self._request("PUT", f"macros/{macro_id}.json", json={"macro": fields})["macro"])

    def create_macro(self, title: str, actions: list[dict], description: str = "") -> Macro:
        """Create an inactive macro; activating it goes through a changeset."""
        macro = {"title": title, "actions": actions, "description": description, "active": False}
        return macro_from_payload(self._request("POST", "macros.json", json={"macro": macro})["macro"])

    def list_groups(self) -> list[dict]:
        return list(self._iter_pages("groups.json", "groups"))

    def list_agents(self) -> list[dict]:
        """Agents and admins of the account, never end users."""
        return list(self._iter_pages("users.json", "users", {"role[]": ["agent", "admin"]}))

    def list_ticket_fields(self) -> list[dict]:
        return list(self._iter_pages("ticket_fields.json", "ticket_fields"))

    def list_ticket_forms(self) -> list[dict]:
        return list(self._iter_pages("ticket_forms.json", "ticket_forms"))

    def list_triggers(self) -> list[dict]:
        return list(self._iter_pages("triggers.json", "triggers"))

    def lookup(self, resource: str, item_id: int | str) -> Optional[dict]:
        """One account object (groups, users, ticket_fields, brands, ticket_forms…); None once deleted or for an end user."""
        try:
            data = self._get(f"{resource}/{item_id}.json")
        except ZendeskError as exc:
            if exc.status_code != 404:
                raise
            return None
        item = next(iter(data.values()))
        # Why: la fiche d'un usager porte son nom, son e-mail et son téléphone ; seuls les agents et admins se lisent.
        return None if resource == "users" and item.get("role") == "end-user" else item
