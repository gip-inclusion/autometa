"""Masks the users in what Zendesk answers, whatever the endpoint; only known harmless paths pass unread."""

import html
import mimetypes
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Optional

from .masking import MaskedTicket, MaskingUnavailable, Requester, Zone
from .masking.labels import initials, label
from .masking.rules import name_words
from .pii import redact_nir

Mask = Callable[[list[Zone], Requester, list[str]], MaskedTicket]

WITHHELD = "[texte non transmis : masquage des usagers indisponible]"

# Zendesk objects that hold no user's data: help centre, macros, settings, counts and times. Any other path is masked.
CLEAR_PATH = re.compile(
    r"help_center/(?:articles(?:/\d+(?:/translations(?:/[\w-]+)?|/labels)?|/search)?"
    r"|sections(?:/\d+(?:/articles)?)?|categories(?:/\d+(?:/sections)?)?)(?:\.json)?"
    r"|guide/permission_groups(?:\.json)?|macros(?:/\d+|/active|/search)?(?:\.json)?"
    r"|(?:groups|brands|triggers|ticket_fields|ticket_forms|custom_statuses)(?:/\d+)?(?:\.json)?"
    r"|views(?:/active|/\d+|/\d+/count|/count|/count_many)?(?:\.json)?"
    r"|search/count(?:\.json)?|users/me(?:\.json)?|tickets/\d+/metrics(?:\.json)?"
)
WHOLE_TICKET = re.compile(r"tickets/(\d+)(?:/comments)?(?:\.json)?")

# Texts Zendesk writes itself: they never hold what a person typed.
CLEAR_KEYS = frozenset(
    "url created_at updated_at due_at generated_timestamp last_login_at status priority type result_type role locale "
    "time_zone iana_time_zone channel rel content_type encoded_id next_page previous_page after_cursor before_cursor "
    "after_url before_url support_type score tags ticket_restriction malware_scan_result field_name id".split()
)
# Why: an address, a place, a face, a voice or a file cannot be masked, and none is needed to answer.
DROPPED_KEYS = frozenset(
    "metadata content_url mapped_content_url thumbnails photo ip_address location recording_url".split()
)
MESSAGE_KEYS = ("plain_body", "body", "html_body")
RECORD_KEYS = {"name": "", "email": "courriel", "phone": "téléphone"}
RECORD_CLEAR_KEYS = CLEAR_KEYS | {"default_group_id", "organization_id", "locale_id", "active", "verified", "suspended"}

# Fields of the support's form that say who is who; the others are masked without a title.
REQUESTER_TYPE_FIELD = 15923279049745
ORGANISATION_FIELD = 16096931518225
FIELD_KINDS = {
    ORGANISATION_FIELD: "field:Nom structure",
    16096639918353: "field:SIRET structure",
    16097113053073: "field:Email et/ou ID candidat",
    30473760509585: "field:Numéro de téléphone",
    20561899067793: "message",
}


# The two notifications of a clearance to check, written by our own tools: their labels, and who sends them.
CLEARANCE_TAGS = frozenset({"zammadix_verification-habilitation", "zammadix_habilitation_prefectorale"})
CLEARANCE_SENDERS = ("@inclusion.beta.gouv.fr", "@tally.so")
CLEARANCE_ORGANISATION = re.compile(r"^\s*(?:ID de l['’]organisation|ID\s*:)\s*(\d+)\s*$", re.M)
CLEARANCE_NAME = re.compile(r"^\s*Nom\s*:[ \t]*(\S.*?)\s*$", re.M)
CLEARANCE_TYPE = re.compile(r"^\s*Type sélectionné[^:\n]*:[ \t]*(\S.*?)\s*$", re.M)
CLEARANCE_DOCUMENT = re.compile(r'href="(https://storage\.tally\.so/[^"]+)"')


@dataclass
class ClearanceRequest:
    """What checking an organisation's clearance needs from its ticket, and nothing of the person who asked."""

    ticket_id: int
    organisation_id: int
    organisation_name: Optional[str]
    declared_type: Optional[str]
    document_url: Optional[str]


@dataclass
class Slot:
    """Where a text sits in the answer, and what it is."""

    holder: dict | list
    key: Any
    zone: Zone
    as_html: bool = False
    is_number: bool = False
    is_aside: bool = False


def is_clear(path: str) -> bool:
    return bool(CLEAR_PATH.fullmatch(path.split("?")[0].strip("/")))


def whole_ticket_id(path: str) -> Optional[int]:
    match = WHOLE_TICKET.fullmatch(path.split("?")[0].strip("/"))
    return int(match[1]) if match else None


def keep_only(payload: dict, keys: tuple[str, ...]) -> dict:
    """The answer with its rows reduced to these keys, and the people it came with."""

    def reduced(row: dict) -> dict:
        kept = {key: row[key] for key in keys if key in row}
        if "custom_fields" in kept:
            # Why: the form repeats the whole message, long to mask; these two say who is who around the subject.
            useful = (REQUESTER_TYPE_FIELD, ORGANISATION_FIELD)
            kept["custom_fields"] = [field for field in kept["custom_fields"] or [] if field["id"] in useful]
        return kept

    return {
        name: [reduced(row) for row in value] if isinstance(value, list) and name != "users" else value
        for name, value in payload.items()
    }


def plain(text: str) -> str:
    return html.unescape(text).replace("\xa0", " ")


def hide_file_name(name: str) -> str:
    """Only the extension stays: a name made of ordinary words may still be someone's."""
    extension = f".{name.rpartition('.')[2]}" if mimetypes.guess_type(name)[0] else ""
    return label("", "?", "nom de fichier") + extension


def is_long_number(value: Any) -> bool:
    """A number that may be a phone or a social security number, unlike a count or a size."""
    return type(value) in (int, float) and value >= 1e8


def written_number(text: str) -> str:
    """A phone number as people write it: a number field loses its leading zero or its plus sign."""
    if re.fullmatch(r"[1-9]\d{8}", text):
        return f"0{text}"
    return f"+{text}" if re.fullmatch(r"33[1-9]\d{8}", text) else text


def is_staff(user: dict) -> bool:
    return user.get("role") in ("agent", "admin")


def is_user_record(item: Any) -> bool:
    return isinstance(item, dict) and "role" in item and "email" in item


def requester_of(ticket: dict, users: dict[int, dict]) -> Requester:
    record = users.get(ticket.get("requester_id") or ticket.get("author_id"), {})
    fields = {field["id"]: field["value"] for field in ticket.get("custom_fields") or []}
    declared = fields.get(REQUESTER_TYPE_FIELD) or ("candidat" if "candidat" in (ticket.get("tags") or []) else None)
    return Requester(record.get("name") or "", record.get("email") or "", declared)


def author_of(comment: dict, requester_id: Optional[int], users: dict[int, dict]) -> str:
    if comment.get("public") is False:
        return "note"
    if comment.get("author_id") == requester_id:
        return "requester"
    return "support" if is_staff(users.get(comment.get("author_id"), {})) else "other"


def slots_of(node: Any, author: str = "requester") -> Iterator[Slot]:
    """Every text of an answer that a person may have typed; drops what cannot be masked."""
    if isinstance(node, list):
        for rank, item in enumerate(node):
            if isinstance(item, str):
                yield Slot(node, rank, Zone("message", author, plain(item)))
            elif is_long_number(item):
                yield Slot(node, rank, Zone("message", author, written_number(str(item))), is_number=True)
            else:
                yield from slots_of(item, author)
        return
    if not isinstance(node, dict):
        return
    for key in DROPPED_KEYS & node.keys():
        del node[key]
    message = next((node[key] for key in MESSAGE_KEYS if isinstance(node.get(key), str) and node[key].strip()), "")
    if message and message == node.get("html_body"):
        message = re.sub(r"<[^>]*>", " ", message)
    for key, value in list(node.items()):
        if key in CLEAR_KEYS or value is None or value == "":
            continue
        if key.endswith(("_id", "_ids")) and not isinstance(value, str):
            continue
        if key in MESSAGE_KEYS and isinstance(value, str):
            yield Slot(node, key, Zone("message", author, plain(message)), as_html=key == "html_body")
        elif key in ("custom_fields", "fields") and isinstance(value, list):
            for field in value:
                if field.get("value") not in (None, "", True, False) and field["id"] != REQUESTER_TYPE_FIELD:
                    kind = FIELD_KINDS.get(field["id"], "field:")
                    yield Slot(field, "value", Zone(kind, author, written_number(plain(str(field["value"])))))
        elif is_long_number(value):
            yield Slot(node, key, Zone("message", author, written_number(str(value))), is_number=True)
        elif isinstance(value, str) and key == "file_name":
            node[key] = hide_file_name(value)
        elif isinstance(value, str):
            kind = "subject" if key in ("subject", "raw_subject") else "message"
            yield Slot(node, key, Zone(kind, author, plain(value)), is_aside=kind == "message")
        else:
            yield from slots_of(value, author)


def reading_order(slot: Slot) -> int:
    """The subject, the form, the conversation, then the rest: labels are numbered in this order."""
    if slot.is_aside:
        return 3
    return 0 if slot.zone.kind == "subject" else 1 if slot.zone.kind.startswith("field:") else 2


def fill(slots: list[Slot], texts: list[str]) -> None:
    for slot, text in zip(slots, texts, strict=True):
        # Why: a second net, on the number's key alone, for spellings the masking rules do not know.
        text = redact_nir(text)
        if slot.is_number and text == slot.zone.text:
            continue
        slot.holder[slot.key] = f"<p>{html.escape(text).replace('\n', '<br>')}</p>" if slot.as_html else text


def mask_slots(
    slots: list[Slot], requester: Requester, staff: list[str], mask: Mask, people: tuple[str, ...] = ()
) -> list[list[str]]:
    """Masks the texts in place, each distinct one read once; gives the labels found for each name in people."""
    slots = sorted(slots, key=reading_order)
    zones: dict[tuple[str, str], Zone] = {}
    keys = [(slot.zone.kind, " ".join(slot.zone.text.split())) for slot in slots]
    for key, slot in zip(keys, slots, strict=True):
        zones.setdefault(key, slot.zone)
    if not zones and not any(people):
        return [[] for _ in people]
    masked = mask([*zones.values(), *(Zone("field:", "other", name) for name in people)], requester, staff)
    texts = dict(zip(zones, masked.texts))
    fill(slots, [texts[key] for key in keys])
    return masked.labels[len(zones) :]


def record_initials(user: dict) -> str:
    """Zendesk names after their address or their number the people it knows nothing else of."""
    name = user.get("name") or ""
    return "" if re.search(r"[@\d]", name) else initials(name_words(name))


def mask_record(user: dict, requester: Requester, number: str, name: str = "") -> dict:
    """A user's record reduced to what is safe; a professional's name, e-mail and phone stay. `name` is their label."""
    readable = requester.role == "professional" and not name
    kept = {key: value for key, value in user.items() if key in RECORD_CLEAR_KEYS}
    for key, kind in RECORD_KEYS.items():
        if key in user:
            masked = label("", number, kind) if kind else name or label(record_initials(user), number)
            kept[key] = user[key] if readable or not user[key] else masked
    return kept


def mask_whole(ticket: dict, comments: list[dict], users: list[dict], mask: Mask) -> dict:
    """A ticket, its comments and its people, with one label per person throughout."""
    by_id = {user["id"]: user for user in users}
    requester = requester_of(ticket, by_id)
    ticket.pop("description", None)
    # Why: Zendesk repeats every field value under « fields ».
    ticket.pop("fields", None)
    slots = list(slots_of(ticket))
    for comment in comments:
        slots += slots_of(comment, author_of(comment, ticket.get("requester_id"), by_id))
    members = [user for user in users if not is_staff(user)]
    staff = [user["name"] for user in users if is_staff(user) and user.get("name")]
    labels = mask_slots(slots, requester, staff, mask, tuple(user.get("name") or "" for user in members))
    masked_users = [user for user in users if is_staff(user)]
    for user, found in zip(members, labels, strict=True):
        number = re.search(r"\[USAGER ([\d?]+)", found[0])[1] if found else "?"
        own = requester if user["id"] == ticket.get("requester_id") else Requester(email=user.get("email") or "")
        masked_users.append(mask_record(user, own, number, found[0] if found else ""))
    # Why: Zendesk's description is the first comment's text; read twice, its clues would count twice.
    ticket["description"] = comments[0].get("body", "") if comments else ""
    ticket["fields"] = ticket.get("custom_fields")
    return {"ticket": ticket, "comments": comments, "users": masked_users}


def without_numbers(masked: MaskedTicket) -> MaskedTicket:
    """Read alone, a subject does not say who [USAGER 1] is in the ticket: a list never numbers people."""
    return MaskedTicket([re.sub(r"\[USAGER [\d?]+", "[USAGER", text) for text in masked.texts], masked.labels)


def mask_answer(payload: dict, mask: Mask) -> dict:
    """Any other answer, item by item; a list keeps its rows, dates and tags when their texts cannot be masked."""
    users = {user["id"]: user for user in payload.get("users") or []}
    staff = [user["name"] for user in users.values() if is_staff(user) and user.get("name")]

    def mask_item(item: Any, is_row: bool) -> Any:
        if is_user_record(item):
            own = Requester(item.get("name") or "", item.get("email") or "")
            return item if is_staff(item) else mask_record(item, own, "")
        slots = list(slots_of(item))
        if not slots:
            return item
        try:
            mask_slots(slots, requester_of(item, users), staff, lambda *ticket: without_numbers(mask(*ticket)))
        except MaskingUnavailable:
            if not is_row:
                raise
            fill(slots, [WITHHELD] * len(slots))
        return item

    masked = {}
    for key, value in payload.items():
        if isinstance(value, list) and all(isinstance(row, dict) for row in value):
            masked[key] = [mask_item(row, True) for row in value]
        elif isinstance(value, dict):
            masked[key] = mask_item(value, False)
        else:
            masked[key] = mask_item({key: value}, False)[key]
    return masked


def clearance_request(ticket: dict, comments: list[dict], users: list[dict]) -> Optional[ClearanceRequest]:
    """Read by code in the notification's fixed lines; None for any other ticket."""
    if not comments or CLEARANCE_TAGS.isdisjoint(ticket.get("tags") or []):
        return None
    sender = next((user.get("email") or "" for user in users if user["id"] == comments[0]["author_id"]), "")
    text = plain(comments[0].get("plain_body") or "")
    organisation = CLEARANCE_ORGANISATION.search(text)
    if not organisation or not sender.endswith(CLEARANCE_SENDERS):
        return None
    name, declared = CLEARANCE_NAME.search(text), CLEARANCE_TYPE.search(text)
    document = CLEARANCE_DOCUMENT.search(comments[0].get("html_body") or "")
    return ClearanceRequest(
        ticket_id=ticket["id"],
        organisation_id=int(organisation[1]),
        organisation_name=name[1] if name else None,
        declared_type=declared[1] if declared else None,
        document_url=html.unescape(document[1]) if document else None,
    )
