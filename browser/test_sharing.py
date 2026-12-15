"""Preuves navigateur — le partage d'une conversation : son panneau, ses membres, la mention d'une personne."""

import uuid
from collections.abc import Callable, Iterator
from typing import NamedTuple

import pytest
from playwright.sync_api import Page, Route, expect
from sqlalchemy import delete

from web import users
from web.db import get_db
from web.models import ConversationMember, User

pytestmark = pytest.mark.browser

PHONE = {"width": 375, "height": 667}
READ_ONLY = "Lecture seule. Dupliquez la conversation pour continuer de votre côté."


class Person(NamedTuple):
    email: str
    name: str
    first_name: str


@pytest.fixture
def known_person() -> Iterator[Callable[..., Person]]:
    """Écrit des personnes connues d'Autometa, au prénom unique sauf demande contraire, et les retire en fin de test."""
    created = []

    def create(first_name: str | None = None, last_name: str = "Martin") -> Person:
        first_name = first_name or f"Noa{uuid.uuid4().hex[:8]}"
        person = Person(f"{first_name}.{last_name}@example.org".lower(), f"{first_name} {last_name}", first_name)
        users.seen(person.email, person.name)
        created.append(person.email)
        return person

    yield create
    with get_db() as session:
        session.execute(delete(ConversationMember).where(ConversationMember.email.in_(created)))
        session.execute(delete(User).where(User.email.in_(created)))


def open_conversation(page: Page, conversation: str) -> None:
    page.goto(f"/c/{conversation}", wait_until="domcontentloaded")


def open_panel(page: Page) -> None:
    page.locator("#convShareBtn").click()
    expect(page.locator("#convSharePanel")).to_be_visible()


def member_row(page: Page, person: Person):
    return page.locator(f'#convShareMembers li[data-member="{person.email}"]')


def add_through_the_field(page: Page, person: Person, pick: str = "Enter") -> None:
    """La propriétaire, panneau ouvert, cherche la personne par son prénom et la choisit au clavier ou à la souris."""
    field = page.locator("#convShareAdd")
    field.press_sequentially(person.first_name.lower())
    option = page.locator("#convSharePeople li")
    expect(option).to_have_count(1)
    expect(option).to_contain_text(person.name)
    expect(option).to_contain_text(person.email)
    if pick == "Enter":
        field.press("Enter")
    else:
        option.click()
    expect(member_row(page, person)).to_contain_text(person.name)
    expect(page.locator("#convSharePanel")).to_be_visible()
    expect(page.locator("#convShareAdd")).to_have_value("")


def mock_job_names(page: Page, names: list[str]) -> None:
    # Why: le service de jobs est externe ; seule sa liste de noms est simulée, l'interface est réelle.
    def fulfill(route: Route) -> None:
        route.fulfill(json={"names": names})

    page.route("**/api/jobs/pipelines/names", fulfill)


def test_a_member_added_by_the_owner_writes_finds_the_conversation_then_leaves_it(
    conversation: str, page: Page, page_as: Callable[[str], Page], known_person: Callable[..., Person]
):
    noa = known_person()
    member = page_as(noa.email)
    open_conversation(member, conversation)
    expect(member.locator(".chat-bar-readonly")).to_contain_text(READ_ONLY)
    expect(member.locator("#forkFromNotice")).to_be_visible()
    expect(member.locator("#chatInput")).to_have_count(0)
    expect(member.locator("#sidebar-shared")).to_have_count(0)
    open_panel(member)
    expect(member.locator("#convSharePanel input[name=access]")).to_have_count(2)
    for radio in member.locator("#convSharePanel input[name=access]").all():
        expect(radio).to_be_disabled()
    expect(member.locator("#convShareAdd, .conv-share-remove, #convShareLeave")).to_have_count(0)

    open_conversation(page, conversation)
    expect(page.locator("#convShareBtn")).to_have_attribute("data-access", "shared")
    expect(page.locator("#convShareBtn")).to_contain_text("Visible")
    expect(page.locator("#convShareCount")).to_have_count(0)
    open_panel(page)
    add_through_the_field(page, noa)
    expect(page.locator("#convShareCount")).to_have_text("· 2")
    expect(page.locator(".event-member_joined")).to_have_text(f"{noa.name} a rejoint la conversation.")

    member.reload(wait_until="domcontentloaded")
    expect(member.locator(".event-member_joined")).to_have_text(f"{noa.name} a rejoint la conversation.")
    member.locator("#chatInput").fill("Question d'un membre")
    member.locator("#chatSendBtn").click()
    expect(member.locator(".event-final-answer").last).to_contain_text(
        "Réponse factice : Question d'un membre", timeout=15000
    )
    member.reload(wait_until="domcontentloaded")
    expect(member.locator(f'#sidebar-shared a[href="/c/{conversation}"]')).to_be_visible()
    expect(member.locator("#sidebar-shared-title")).to_have_text("Partagées avec moi")
    member.goto("/conversations?show=shared", wait_until="domcontentloaded")
    expect(member.locator(f'#main a[href="/c/{conversation}"]')).to_have_count(1)

    open_conversation(member, conversation)
    open_panel(member)
    expect(member_row(member, noa)).to_contain_text("(vous)")
    member.locator("#convShareLeave").click()
    expect(member.locator(".chat-bar-readonly")).to_contain_text(READ_ONLY)
    expect(member.locator("#chatInput")).to_have_count(0)
    expect(member.locator(f'#sidebar-shared a[href="/c/{conversation}"]')).to_have_count(0)
    member.goto("/conversations?show=shared", wait_until="domcontentloaded")
    expect(member.locator(f'#main a[href="/c/{conversation}"]')).to_have_count(0)
    page.reload(wait_until="domcontentloaded")
    expect(page.locator(".event-member_left")).to_have_text(f"{noa.name} ne fait plus partie de la conversation.")


def test_the_owner_removes_a_member_with_the_cross(
    conversation: str, page: Page, page_as: Callable[[str], Page], known_person: Callable[..., Person]
):
    noa = known_person()
    open_conversation(page, conversation)
    open_panel(page)
    add_through_the_field(page, noa, pick="click")
    member = page_as(noa.email)
    open_conversation(member, conversation)
    expect(member.locator("#chatInput")).to_be_visible()

    member_row(page, noa).locator(".conv-share-remove").click()

    expect(member_row(page, noa)).to_have_count(0)
    expect(page.locator("#convSharePanel")).to_be_visible()
    expect(page.locator("#convShareCount")).to_have_count(0)
    member.reload(wait_until="domcontentloaded")
    expect(member.locator(".chat-bar-readonly")).to_contain_text(READ_ONLY)
    expect(member.locator("#chatInput")).to_have_count(0)


def test_mentioning_a_person_makes_them_a_member_until_undone_and_job_names_still_complete(
    conversation: str, page: Page, known_person: Callable[..., Person]
):
    noa = known_person()
    handle = noa.first_name
    job = f"{handle.lower()}-veille"
    mock_job_names(page, [job, "veille-dora", "veille-emplois"])
    open_conversation(page, conversation)
    chat = page.locator("#chatInput")
    options = page.locator("#jobMentions li")

    chat.click()
    chat.press_sequentially("que donne @veil")
    expect(options).to_have_text(["@veille-dora", "@veille-emplois"])
    chat.press("ArrowDown")
    chat.press("Enter")
    expect(chat).to_have_value("que donne @veille-emplois ")
    expect(page.locator("#jobMentions")).to_be_hidden()

    chat.fill("")
    chat.press_sequentially(f"Qu'en pense @{handle.lower()[:-1]}")
    expect(options).to_have_count(2)
    expect(options.nth(0)).to_have_class("person")
    expect(options.nth(0)).to_contain_text(f"@{handle} · {noa.name}")
    expect(options.nth(0)).to_contain_text(noa.email)
    expect(options.nth(1)).to_have_text(f"@{job}")
    chat.press("Enter")
    expect(chat).to_have_value(f"Qu'en pense @{handle} ")
    expect(page.locator("#jobMentions")).to_be_hidden()

    chat.press_sequentially("?")
    page.locator("#chatSendBtn").click()

    notice = page.locator("#shareNotice")
    expect(notice).to_contain_text(f"{noa.name} a rejoint la conversation.")
    expect(member_row(page, noa)).to_have_count(1)
    expect(page.locator("#convShareCount")).to_have_text("· 2")
    expect(page.locator(".event-final-answer")).to_have_count(2, timeout=15000)

    notice.locator(".share-notice-undo", has_text="Annuler").click()

    expect(notice).to_be_hidden()
    expect(member_row(page, noa)).to_have_count(0)
    expect(page.locator("#convShareCount")).to_have_count(0)
    page.reload(wait_until="domcontentloaded")
    expect(member_row(page, noa)).to_have_count(0)


def test_the_at_list_of_a_member_who_is_not_the_owner_offers_no_people(
    conversation: str, page: Page, page_as: Callable[[str], Page], known_person: Callable[..., Person]
):
    noa, other = known_person(), known_person()
    job = f"{other.first_name.lower()}-veille"
    open_conversation(page, conversation)
    open_panel(page)
    add_through_the_field(page, noa)
    member = page_as(noa.email)
    mock_job_names(member, [job])
    open_conversation(member, conversation)

    chat = member.locator("#chatInput")
    chat.click()
    chat.press_sequentially(f"@{other.first_name.lower()}")

    expect(member.locator("#jobMentions li")).to_have_text([f"@{job}"])
    expect(member.locator("#jobMentions li.person")).to_have_count(0)


def test_two_people_with_the_same_first_name_are_mentioned_by_the_local_part_of_their_address(
    visit: Callable[[str], None], page: Page, known_person: Callable[..., Person]
):
    first_name = f"Sacha{uuid.uuid4().hex[:8]}"
    people = [known_person(first_name, last_name) for last_name in ("Durand", "Petit")]
    mock_job_names(page, [])
    visit("/c/new")

    chat = page.locator("#chatInput")
    chat.click()
    chat.press_sequentially(f"@{first_name.lower()}")

    expect(page.locator("#jobMentions li.person")).to_have_count(2)
    for person in people:
        local_part = person.email.partition("@")[0]
        expect(page.locator(f'#jobMentions li.person[data-email="{person.email}"]')).to_contain_text(
            f"@{local_part} · {person.name}"
        )


def test_the_panel_drops_under_its_button_on_a_desktop_and_fills_a_phone_screen(conversation: str, page: Page):
    open_conversation(page, conversation)
    panel = page.locator("#convSharePanel")
    open_panel(page)
    button, box = page.locator("#convShareBtn").bounding_box(), panel.bounding_box()
    assert box["y"] >= button["y"] + button["height"]
    assert box["width"] < page.viewport_size["width"] / 2
    expect(panel.locator(".btn-close")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()

    page.set_viewport_size(PHONE)
    open_panel(page)
    assert panel.bounding_box() == {"x": 0, "y": 0, **PHONE}
    panel.locator(".btn-close").click()
    expect(panel).to_be_hidden()


def test_the_link_of_the_conversation_is_copied_from_the_panel(conversation: str, page: Page, base_url: str):
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    open_conversation(page, conversation)
    open_panel(page)

    page.locator("#convShareLink").click()

    expect(page.locator("#convShareLink")).to_have_text("Lien copié")
    assert page.evaluate("navigator.clipboard.readText()") == f"{base_url}/c/{conversation}"
