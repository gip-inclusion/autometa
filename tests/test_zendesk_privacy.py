"""No answer of Zendesk may reach the agent with a user in it. Every person here is invented."""

import copy
import json
import logging
import re
from dataclasses import astuple

import httpx
import pytest

from lib import query, zendesk, zendesk_privacy
from lib.masking import MaskedTicket, MaskingUnavailable, OutOfTime, TicketNotMasked, service
from lib.masking.ticket import Found
from lib.query import CallerType
from lib.zendesk import TicketWithheld, ZendeskAPI, ZendeskError

BASE = "https://emplois.zendesk.com/api/v2/"
USER = "Théo Marchadier"
USER_EMAIL = "theo.marchadier@messagerie.example"
USER_PHONE = "06 39 98 12 47"
SECRETS = ("Marchadier", "marchadier", "Théo", "theo.", "39 98 12 47", "39981247", "192.0.2.7", "Roubaix")

STAFF = {"id": 1, "name": "Inès Roche", "email": "ines.roche@support.example", "role": "agent"}
EMPLOYER = {
    "id": 2,
    "name": "Claire Morel",
    "email": "claire.morel@asso.example",
    "phone": "01 99 00 12 34",
    "role": "end-user",
    "notes": f"Suit {USER}",
}
CANDIDATE = {
    "id": 3,
    "name": USER,
    "email": USER_EMAIL,
    "phone": USER_PHONE,
    "role": "end-user",
    "alias": USER,
    "photo": {"content_url": "https://x.example/theo.jpg"},
    "user_fields": {"adresse": "Roubaix"},
}


def comment(comment_id, author, text, public=True):
    return {
        "id": comment_id,
        "type": "Comment",
        "author_id": author["id"],
        "body": text,
        "plain_body": text.replace(" ", "&nbsp;", 1),
        "html_body": f'<div><b>{text}</b> <a href="mailto:{USER_EMAIL}">écrire</a></div>',
        "public": public,
        "created_at": f"2026-12-0{comment_id}T10:00:00Z",
        "attachments": [
            {
                "id": 90 + comment_id,
                "file_name": "CV_Marchadier_Théo.pdf",
                "content_url": "https://emplois.zendesk.com/attachments/token/x/?name=CV_Marchadier.pdf",
                "mapped_content_url": "https://emplois.zendesk.com/attachments/token/x/?name=CV_Marchadier.pdf",
                "content_type": "application/pdf",
                "size": 12,
                "thumbnails": [{"content_url": "https://x.example/Marchadier.png"}],
            }
        ],
        "metadata": {"system": {"ip_address": "192.0.2.7", "location": "Roubaix"}},
        "via": {"channel": "email", "source": {"from": {"name": USER, "address": USER_EMAIL}, "to": {}, "rel": None}},
    }


def ticket(ticket_id=42, **changes):
    first = f"Bonjour, mon salarié {USER}, né le 12/03/1998, est au {USER_PHONE}. Claire Morel, directrice"
    fields = [
        {"id": zendesk_privacy.REQUESTER_TYPE_FIELD, "value": "employeur_siae"},
        {"id": 16097113053073, "value": USER_EMAIL},
        {"id": 30473760509585, "value": 199001234},
        {"id": 16096931518225, "value": "Colibri Services"},
        {"id": 20561899067793, "value": first},
        {"id": 7, "value": None},
        {"id": 8, "value": True},
    ]
    return {
        "url": f"{BASE}tickets/{ticket_id}.json",
        "id": ticket_id,
        "subject": f"PASS IAE de {USER}",
        "raw_subject": f"PASS IAE de {USER}",
        "description": first,
        "status": "open",
        "created_at": "2026-12-01T10:00:00Z",
        "updated_at": "2026-12-02T10:00:00Z",
        "requester_id": 2,
        "assignee_id": 1,
        "tags": ["prolongation"],
        "custom_fields": fields,
        "fields": copy.deepcopy(fields),
        "via": {"channel": "email", "source": {"from": {"name": USER, "address": USER_EMAIL}, "to": {}, "rel": None}},
        "satisfaction_rating": {"score": "good", "comment": f"Merci pour {USER}"},
        **changes,
    }


def comments():
    first = ticket()["description"]
    return [
        comment(1, EMPLOYER, first),
        comment(2, STAFF, f"Bonjour Madame Morel,\n\nLe PASS de {USER} est prolongé.\n\nInès Roche"),
        comment(3, STAFF, f"Fiche : {USER_EMAIL.replace('@', '%40')}", public=False),
    ]


def rows(count=2):
    return [{**ticket(n), "result_type": "ticket"} for n in range(1, count + 1)]


ANSWERS = {
    "tickets/42": {"ticket": ticket(), "users": [STAFF, EMPLOYER, CANDIDATE]},
    "tickets/42/comments": {"comments": comments(), "users": [STAFF, EMPLOYER, CANDIDATE], "count": 3},
    "tickets/42/audits.json": {
        "audits": [
            {
                "id": 1,
                "events": [{"type": "Change", "field_name": "subject", "previous_value": USER}, {"value": 33639981247}],
            }
        ]
    },
    "tickets/show_many.json": {"tickets": rows(), "users": [EMPLOYER]},
    "search.json": {"results": rows(), "users": [EMPLOYER], "next_page": None, "count": 2},
    "views/5/tickets": {"tickets": rows(), "next_page": None},
    "incremental/tickets.json": {"tickets": rows(), "end_time": 1},
    "users/3.json": {"user": CANDIDATE},
    "users/search.json": {"users": [CANDIDATE, STAFF]},
    "users/3/identities.json": {"identities": [{"id": 1, "type": "email", "value": USER_EMAIL}]},
    "requests/42.json": {"request": {"id": 42, "subject": USER, "description": f"Pour le salarié {USER}"}},
    "suspended_tickets.json": {"suspended_tickets": [{"id": 1, "author": {"name": USER, "email": USER_EMAIL}}]},
    "help_center/articles/1/comments.json": {"comments": [{"id": 1, "body": f"Merci, le salarié {USER}"}]},
    "attachments/91.json": {"attachment": comments()[0]["attachments"][0]},
    "channels/voice/calls.json": {
        "calls": [{"id": 1, "data": {"from": "+33639981247", "recording_url": "https://x.example/39981247"}}]
    },
    "autocomplete/tags.json": {"names": [f"salarié {USER}"], "title": f"salarié {USER}"},
}


def names_in(zone):
    """Stands for the name model: every name of these answers, without a word on whose it is."""
    names = re.finditer(r"Théo Marchadier|Claire Morel|Inès Roche|Morel", zone.text) if zone.reads_names else ()
    return [Found(*match.span(), 0.9) for match in names]


def without_model(zones, requester, staff, deadline=None):
    """The masking process's own work, without the name model."""
    ticket = {
        "zones": [astuple(zone) for zone in zones],
        "requester": astuple(requester),
        "staff": staff,
        "names": [names_in(zone) for zone in zones],
    }
    return MaskedTicket(**service.mask(ticket))


@pytest.fixture
def mask(mocker):
    return mocker.patch("lib.zendesk.mask_ticket", side_effect=without_model)


@pytest.fixture
def api(mocker, mask):
    mocker.patch("lib.zendesk.time.sleep")
    client = ZendeskAPI(subdomain="emplois", client_id="cid", client_secret="sec")

    def request(method, url, params=None, json=None):
        path = url.removeprefix(BASE).split("?")[0]
        answer = ANSWERS.get(path) or ANSWERS.get(f"{path}.json") or ANSWERS.get(path.removesuffix(".json"))
        return httpx.Response(200, json=answer, request=httpx.Request(method, url))

    mocker.patch.object(client._client, "request", side_effect=request)
    return client


def leaks(answer):
    written = json.dumps(answer, ensure_ascii=False, default=vars)
    return [secret for secret in SECRETS if secret in written]


@pytest.mark.parametrize("path", ANSWERS)
def test_no_answer_holds_a_user_whatever_the_endpoint(api, path):
    assert leaks(api._get(path)) == []


@pytest.mark.parametrize("path", ["/tickets/42.json", "tickets/42.json?include=users", "macros/../tickets/42.json"])
def test_no_spelling_of_a_path_skips_the_masking(api, path):
    api._client.request.side_effect = lambda method, url, params=None, json=None: httpx.Response(
        200,
        json=ANSWERS["tickets/42/comments" if url.endswith("/comments") else "tickets/42"],
        request=httpx.Request(method, url),
    )

    assert leaks(api._get(path)) == []


def test_a_ticket_and_its_comments_give_one_label_to_a_person(api):
    subject = api.get_ticket(42).subject
    first, reply, note = api.get_ticket_comments(42)

    assert subject == "PASS IAE de T. M. [USAGER 1]"
    assert first.body == (
        "Bonjour, mon salarié T. M. [USAGER 1], né le [USAGER 1 · date de naissance], est au [USAGER 1 · téléphone]. "
        "Claire Morel, directrice"
    )
    assert "Le PASS de T. M. [USAGER 1] est prolongé" in reply.body
    assert note.body == "Fiche : [USAGER 1 · courriel]"
    assert [c.author_role for c in (first, reply, note)] == ["end-user", "agent", "agent"]
    assert reply.html_body == f"<p>{reply.body.replace('\n', '<br>')}</p>"


def test_one_ticket_is_read_once_for_its_subject_and_its_comments(api, mask):
    api.get_ticket(42)
    api.get_ticket_comments(42)

    assert api._client.request.call_count == 2
    assert mask.call_count == 1


def test_professionals_and_the_support_team_stay_readable(api):
    answer = api._get("tickets/42", {"include": "users"})

    people = {user["id"]: user for user in answer["users"]}
    assert people[1] == STAFF
    assert (people[2]["name"], people[2]["email"], people[2]["phone"]) == (
        "Claire Morel",
        "claire.morel@asso.example",
        "01 99 00 12 34",
    )
    assert people[3]["name"] == "T. M. [USAGER 1]"
    assert people[3]["email"] == "[USAGER 1 · courriel]"


def test_a_list_does_not_number_people_it_cannot_tell_apart(api):
    assert [row.subject for row in api.search_tickets("PASS")] == ["PASS IAE de T. M. [USAGER]"] * 2


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (USER, "T. M. [USAGER]"),
        (USER_EMAIL, "[USAGER]"),
        (USER_PHONE, "[USAGER]"),
        ("Demandeur +33639981247", "[USAGER]"),
    ],
)
def test_a_record_in_a_list_shows_initials_only_of_a_name(api, mocker, name, expected):
    mocker.patch.dict(ANSWERS, {"users/3.json": {"user": {**CANDIDATE, "name": name}}})

    user = api._get("users/3.json")["user"]

    assert (user["name"], user["email"]) == (expected, "[USAGER · courriel]")


def test_every_comment_page_is_read(api):
    pages = [
        {"ticket": ticket(), "users": []},
        {"comments": comments()[:1], "users": [EMPLOYER], "next_page": f"{BASE}tickets/42/comments?page=2"},
        {"comments": comments()[1:], "users": [STAFF], "next_page": None},
    ]
    api._client.request.side_effect = [
        httpx.Response(200, json=page, request=httpx.Request("GET", BASE)) for page in pages
    ]

    assert len(api.get_ticket_comments(42)) == 3


# Why: a counter that breaks without the model would stop dashboards that never show a ticket's text.
def test_counting_reads_no_text_and_needs_no_model(api, mask):
    mask.side_effect = MaskingUnavailable

    assert len(api.view_ticket_dates(5)) == 2
    assert mask.call_count == 0


@pytest.mark.parametrize("read", ["get_ticket", "get_ticket_comments", "first_user_reply"])
def test_without_the_model_a_ticket_is_refused_and_says_why(api, mask, read):
    mask.side_effect = MaskingUnavailable("detail")

    with pytest.raises(
        TicketWithheld, match="Ticket non transmis : le masquage des usagers est indisponible"
    ) as refusal:
        getattr(api, read)(42)

    assert isinstance(refusal.value, ZendeskError)
    assert refusal.value.__suppress_context__


def test_without_the_model_a_list_keeps_its_rows_and_none_of_their_text(api, mask):
    mask.side_effect = MaskingUnavailable

    found = api.search_tickets("PASS")
    listing = api._get("views/5/tickets")

    assert [(row.id, row.created_at[:10], row.tags) for row in found] == [
        (1, "2026-12-01", ["prolongation"]),
        (2, "2026-12-01", ["prolongation"]),
    ]
    assert {row.subject for row in found} == {zendesk_privacy.WITHHELD}
    assert leaks(listing) == []


def test_a_broken_masking_is_not_waited_for_on_every_ticket(api, mask):
    mask.side_effect = MaskingUnavailable

    results = list(api.iter_tickets([42] * 20))

    assert all("Ticket non transmis" in result.error for result in results)
    assert mask.call_count == 1


def test_a_client_reads_again_after_the_repair(api, mask, mocker):
    clock = mocker.patch("lib.zendesk.time.monotonic", return_value=1000.0)
    mask.side_effect = MaskingUnavailable("no answer")
    results = list(api.iter_tickets([42] * 5))
    mask.side_effect = without_model
    clock.return_value += 31

    assert all("Cause : no answer" in result.error for result in results)
    assert api.get_ticket(42).subject == "PASS IAE de T. M. [USAGER 1]"


def test_a_ticket_too_long_says_so_and_does_not_hold_back_the_next(api, mask):
    mask.side_effect = TicketNotMasked("trop long")

    with pytest.raises(TicketWithheld, match=r"\(trop long\)\. Réessayer n'y changera rien"):
        api.get_ticket(42)
    mask.side_effect = without_model

    assert api.get_ticket(42).subject == "PASS IAE de T. M. [USAGER 1]"


def test_a_ticket_out_of_time_may_be_asked_again(api, mask):
    mask.side_effect = OutOfTime()

    with pytest.raises(TicketWithheld, match="Réessayer plus tard"):
        api.get_ticket(42)
    mask.side_effect = without_model

    assert api.get_ticket(42).subject == "PASS IAE de T. M. [USAGER 1]"


@pytest.mark.parametrize("read", [lambda api: api.search_tickets("PASS"), lambda api: api._get("views/5/tickets")])
def test_the_rows_of_an_answer_share_one_deadline(api, mask, read):
    read(api)

    assert mask.call_count == 2
    assert len({call.args[3] for call in mask.call_args_list}) == 1


def test_the_pages_of_a_search_share_one_deadline(api, mask):
    pages = [{"results": rows(1), "next_page": f"{BASE}search.json?page=2"}, {"results": rows(1), "next_page": None}]
    api._client.request.side_effect = [
        httpx.Response(200, json=page, request=httpx.Request("GET", BASE)) for page in pages
    ]

    api.search_tickets("PASS")

    assert mask.call_count == 2
    assert len({call.args[3] for call in mask.call_args_list}) == 1


def test_neither_logs_nor_errors_quote_a_ticket(api, mask, caplog):
    with caplog.at_level(logging.DEBUG):
        api.get_ticket(42)
        mask.side_effect = MaskingUnavailable("ValueError")
        api.search_tickets("PASS")

    assert leaks([record.getMessage() for record in caplog.records]) == []


def test_an_unreadable_answer_is_refused_without_its_text(api):
    api._client.request.side_effect = None
    api._client.request.return_value = httpx.Response(200, text=f"{{{USER}", request=httpx.Request("GET", BASE))

    with pytest.raises(ZendeskError) as refusal:
        api.get_ticket(42)

    assert refusal.value.__cause__ is None
    assert refusal.value.__suppress_context__
    assert leaks(str(refusal.value)) == []


def test_the_dashboards_search_masks_subjects_and_keeps_its_shape(api, mocker):
    mocker.patch("lib.query.get_zendesk").return_value.__enter__.return_value = api

    result = query.execute_zendesk_search("PASS", CallerType.APP)

    assert result.success
    assert [sorted(row) for row in result.data] == [
        ["assignee_id", "created_at", "id", "requester_id", "status", "subject", "tags", "updated_at"]
    ] * 2
    assert leaks(result.data) == []


@pytest.mark.parametrize(
    ("path", "clear"),
    [
        ("help_center/articles.json", True),
        ("help_center/articles/1/translations/fr.json", True),
        ("help_center/sections/2/articles.json", True),
        ("help_center/articles/search.json", True),
        ("help_center/articles/1/labels.json", True),
        ("help_center/categories/3/sections.json", True),
        ("help_center/articles/1/comments.json", False),
        ("help_center/articles/1/subscriptions.json", False),
        ("help_center/articles/1/votes.json", False),
        ("help_center/articles/1/translations/fr/comments.json", False),
        ("guide/search.json", False),
        ("guide/user_segments.json", False),
        ("help_center/community/posts.json", False),
        ("macros/12.json", True),
        ("macros.json", True),
        ("macros/12/apply.json", False),
        ("guide/permission_groups.json", True),
        ("groups/3.json", True),
        ("views/active.json", True),
        ("views/count_many", True),
        ("views/5/tickets", False),
        ("search/count.json", True),
        ("search.json", False),
        ("tickets/42/metrics.json", True),
        ("tickets/42", False),
        ("users/me", True),
        ("users/7.json", False),
        ("organizations/7.json", False),
        ("macros/../tickets/42", False),
    ],
)
def test_only_paths_without_users_are_given_unread(path, clear):
    assert zendesk_privacy.is_clear(path) is clear


def test_people_that_come_with_an_article_are_masked(api, mocker):
    answer = {"articles": [{"id": 1, "title": "Prolonger un PASS"}], "users": [CANDIDATE, STAFF]}
    mocker.patch.dict(ANSWERS, {"help_center/articles.json": answer})

    assert leaks(api._get("help_center/articles.json?include=users")) == []


def test_numbers_typed_in_the_fields_of_an_organisation_or_an_object_are_masked(api, mocker):
    answer = {
        "organization": {
            "id": 30473760509585,
            "group_ids": [16096931518225],
            "organization_fields": {"tel": 639981247, "nir": 198037511604258, "effectif": 12},
        },
        "custom_object_records": [{"id": "a", "custom_object_fields": {"tel": [639981247]}}],
    }
    mocker.patch.dict(ANSWERS, {"organizations/7.json": answer})

    masked = api._get("organizations/7.json")

    assert not [number for number in ("639981247", "198037511604258") if number in json.dumps(masked)]
    assert masked["organization"]["organization_fields"]["effectif"] == 12
    assert masked["organization"]["group_ids"] == [16096931518225]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("CV Pierre Martin.pdf", "[USAGER ? · nom de fichier].pdf"),
        ("attestation_employeur.PDF", "[USAGER ? · nom de fichier].PDF"),
        ("CV.Marchadier", "[USAGER ? · nom de fichier]"),
        ("Marchadier", "[USAGER ? · nom de fichier]"),
    ],
)
def test_a_file_name_is_always_replaced(name, expected):
    assert zendesk_privacy.hide_file_name(name) == expected


def test_the_client_has_no_switch_to_turn_masking_off():
    with pytest.raises(TypeError):
        zendesk.ZendeskAPI(subdomain="x", client_id="c", client_secret="s", redact=False)


def test_a_users_phone_is_masked_even_without_its_leading_zero(api, mocker):
    candidate = ticket(requester_id=3, custom_fields=[{"id": 30473760509585, "value": 639981247}])
    mocker.patch.dict(ANSWERS, {"tickets/42": {"ticket": candidate, "users": [CANDIDATE]}})

    assert api._get("tickets/42")["ticket"]["custom_fields"][0]["value"].endswith("· téléphone]")


def notification(text, link="", sender="noreply@inclusion.beta.gouv.fr", tags=("zammadix_verification-habilitation",)):
    author = {"id": 9, "name": "Plateforme", "email": sender, "role": "end-user"}
    first = {**comment(1, author, "x"), "plain_body": text, "html_body": f'<p>{text}</p><a href="{link}">pièce</a>'}
    return {
        "tickets/42": {"ticket": ticket(tags=list(tags))},
        "tickets/42/comments": {"comments": [first], "users": [author]},
    }


NEW_ORGANISATION = (
    "Une nouvelle organisation est à vérifier.\nOrganisation&nbsp;:\nNom&nbsp;: MAISON DU TILLEUL\nID&nbsp;: 48213\n"
    f"Type sélectionné par l’utilisateur&nbsp;: CCAS - Centre communal\nDemandée par : {USER}"
)
DOCUMENT = "https://storage.tally.so/private/arrete.pdf?id=a&amp;accessToken=b&amp;signature=c"


def test_a_clearance_check_gets_the_organisation_and_not_the_person(api, mask, mocker):
    mocker.patch.dict(ANSWERS, notification(NEW_ORGANISATION))

    found = api.clearance_request(42)

    assert (found.organisation_id, found.organisation_name) == (48213, "MAISON DU TILLEUL")
    assert found.declared_type == "CCAS - Centre communal"
    assert leaks(found) == []
    assert mask.call_count == 0


def test_a_clearance_check_gets_the_link_to_the_document(api, mocker):
    text = "Demande à vérifier\nID de l'organisation 48213\nID de l'utilisateur 1120954"
    tags = ("zammadix_habilitation_prefectorale",)
    mocker.patch.dict(ANSWERS, notification(text, DOCUMENT, "notifications@tally.so", tags))

    found = api.clearance_request(42)

    assert found.organisation_id == 48213
    assert found.document_url == "https://storage.tally.so/private/arrete.pdf?id=a&accessToken=b&signature=c"
    assert "1120954" not in repr(found)


def test_an_empty_line_of_a_clearance_request_never_gives_the_next_one(api, mocker):
    text = f"ID : 48213\nNom :\nDemandée par : {USER}\nType sélectionné par l'utilisateur :\nDemandée par : {USER}"
    mocker.patch.dict(ANSWERS, notification(text))

    found = api.clearance_request(42)

    assert (found.organisation_id, found.organisation_name, found.declared_type) == (48213, None, None)


@pytest.mark.parametrize(
    "changes",
    [{"sender": USER_EMAIL}, {"tags": ("prolongation",)}, {"text": "Bonjour"}],
    ids=["sent by someone else", "another subject", "no organisation"],
)
def test_any_other_ticket_is_not_a_clearance_request(api, mocker, changes):
    mocker.patch.dict(ANSWERS, notification(**{"text": NEW_ORGANISATION, **changes}))

    assert api.clearance_request(42) is None


def test_a_search_does_not_read_the_messages(api, mask):
    api.search_tickets("PASS")

    kinds = {zone.kind for call in mask.call_args_list for zone in call.args[0]}
    assert kinds == {"subject", "field:Nom structure"}
