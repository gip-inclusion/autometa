"""La mémoire d'une personne : ses règles, et le skill /my_memory qui la montre et la change."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tests.memory_desk import ADMIN, ALICE, BOB, ROLE, Desk, held, in_days, proposals, put, today
from web import access, memories, users
from web.database import store
from web.db import get_db
from web.llm_errors import LLMError
from web.models import Memory

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("app")]


@pytest.fixture
def desk(mocker, capsys):
    return Desk(mocker, capsys)


def test_dod_1_the_command_adds_edits_dates_and_removes_and_other_conversations_see_it(desk):
    desk.says("/my_memory retiens que je suis chargée de mission data")
    memory_id = desk.adds()["memory"]

    desk.says("/my_memory montre")
    assert ROLE in desk.runs("show")[1]

    desk.says("/my_memory corrige mon rôle, jusqu'à la semaine prochaine")
    assert desk.runs("edit", memory_id, "--text", "Responsable data", "--expires", in_days(7))[0] == 0
    shown = desk.runs("show")[1]
    assert "Responsable data" in shown and ROLE not in shown
    assert f"jusqu'au {today() + timedelta(days=7):%d/%m/%Y}" in shown

    assert desk.runs("edit", memory_id, "--no-expiry")[0] == 0
    assert "jusqu'au" not in desk.runs("show")[1]

    desk.says("/my_memory oublie mon rôle")
    assert desk.runs("remove", memory_id)[0] == 0
    assert held() == []


@pytest.mark.parametrize("who", [BOB, ADMIN])
@pytest.mark.parametrize("command", [("edit", "--text", "Volé"), ("remove",)])
def test_dod_2_the_memory_of_someone_else_is_not_found_even_for_an_admin(desk, mocker, who, command):
    mocker.patch("web.config.ADMIN_USERS", [ADMIN])
    theirs = put(ROLE)
    name, *more = command
    desk.says("/my_memory change le souvenir d'Alice", who)

    code, said = desk.runs(name, theirs, *more)
    proposed, refused = desk.runs("propose-remove", theirs)

    assert (code, proposed) == (1, 1)
    assert "introuvable" in said and "introuvable" in refused
    assert held() == [ROLE]
    assert ROLE not in desk.runs("show")[1]


def test_dod_2_a_command_left_over_from_someone_else_s_turn_changes_nobody_s_memory(desk):
    conv = desk.says("/my_memory ajoute", BOB)
    store.update_conversation(conv, access=access.OPEN)
    desk.says("/my_memory ajoute", ALICE, conv)
    desk.who = BOB

    code, said = desk.runs("add", "--section", "who", "--text", "Écrit trop tard")

    assert code == 1 and "en cours" in said
    assert held() == held(BOB) == []


def test_dod_4_a_conversation_born_on_slack_shows_and_changes_nothing_even_from_the_site(desk):
    conv, _ = store.slack_thread_conversation("C0MEMORY01", "1700000000.000100", ALICE)
    memory_id = put(ROLE)

    for from_slack in (True, False):
        desk.says("/my_memory montre", ALICE, conv, from_slack)
        for command in (
            ("show",),
            ("add", "--section", "who", "--text", "x"),
            ("remove", memory_id),
            ("propose-add", "--section", "who", "--text", "x"),
        ):
            code, said = desk.runs(*command)
            assert code == 1 and "que sur le site" in said and ROLE not in said
    assert held() == [ROLE] and proposals() == []


@pytest.mark.parametrize(
    "message",
    ["retiens que je suis data", "Lance /my_memory pour moi", "/my_memoryx ajoute", "/my_memory-x", ""],
)
def test_dod_7_without_the_command_first_the_skill_writes_nothing_and_only_a_card_is_possible(desk, message):
    memory_id = put(ROLE)
    desk.says(message)

    for command in (
        ("add", "--section", "who", "--text", "x"),
        ("edit", memory_id, "--text", "x"),
        ("remove", memory_id),
    ):
        code, said = desk.runs(*command)
        assert code == 1 and "/my_memory" in said

    assert held() == [ROLE]
    assert desk.runs("propose-remove", memory_id)[0] == 0
    assert held() == [ROLE]


@pytest.mark.parametrize("message", ["/my_memory", "/my_memory ajoute", "/my_memory\najoute"])
def test_dod_7_with_the_command_first_the_skill_writes(desk, message):
    desk.says(message)
    desk.adds()
    assert held() == [ROLE]


def test_dod_7_the_message_that_counts_is_the_one_being_answered(desk):
    conv = desk.says("/my_memory montre")
    desk.says("et sinon, les chiffres de mai ?", conv=conv)

    assert desk.runs("add", "--section", "who", "--text", "x")[0] == 1


def fill(size: int) -> list[int]:
    """Des souvenirs dont les tailles font `size` caractères."""
    sizes = [300] * (size // 300) + ([size % 300] if size % 300 else [])
    return [put(f"{n:03d}".ljust(length, "x")) for n, length in enumerate(sizes)]


@pytest.mark.parametrize(
    "size, gauge, warned",
    [(0, "0 / 4 000", False), (3599, "3 599 / 4 000", False), (3600, "3 600 / 4 000", True)],
)
def test_dod_8_showing_gives_the_size_and_warns_from_nine_tenths(desk, size, gauge, warned):
    fill(size)
    desk.says("/my_memory montre")

    shown = desk.runs("show")[1]

    assert f"{gauge} caractères" in shown
    assert ("bientôt pleine" in shown) is warned


def test_dod_8_a_full_memory_refuses_an_addition_but_not_a_replacement_that_fits_nor_a_removal(desk):
    first, second, *_ = fill(3990)
    desk.says("/my_memory ajoute")

    code, said = desk.runs("add", "--section", "who", "--text", "y" * 11)
    assert code == 1 and "4 001 / 4 000" in said
    assert desk.runs("propose-add", "--section", "who", "--text", "y" * 11)[0] == 1
    assert len(held()) == 14

    assert desk.runs("add", "--section", "who", "--text", "y" * 10)[0] == 0
    assert desk.runs("edit", first, "--text", "z" * 300)[0] == 0
    assert desk.runs("remove", second)[0] == 0


def test_dod_8_two_additions_at_once_never_go_over(desk):
    fill(3900)
    desk.says("/my_memory ajoute")

    def add(letter: str) -> bool:
        try:
            memories.change(desk.conv, ALICE, memories.Change("add", section="who", text=letter * 60), direct=True)
        except memories.Refused:
            return False
        return True

    with ThreadPoolExecutor(4) as pool:
        added = list(pool.map(add, "abcd"))

    assert added.count(True) == 1
    assert sum(map(len, held())) == 3960


def test_dod_8_merging_two_addresses_keeps_every_memory_and_still_lets_it_shrink(desk):
    first, *_ = fill(3900)
    for n in range(10):
        put(f"b{n}".ljust(300, "x"), BOB)

    users.rename(BOB, ALICE)

    assert len(held()) == 23 and held(BOB) == []
    desk.says("/my_memory raccourcis")
    assert "6 900 / 4 000" in desk.runs("show")[1]
    assert desk.runs("edit", first, "--text", "plus court")[0] == 0
    assert desk.runs("add", "--section", "who", "--text", "encore")[0] == 1


@pytest.mark.parametrize("days", [0, -1])
def test_dod_9_a_term_of_today_or_before_is_refused(desk, days):
    memory_id = put(ROLE)
    desk.says("/my_memory donne une échéance")

    for command in (("add", "--section", "work", "--text", "Campagne"), ("edit", memory_id)):
        code, said = desk.runs(*command, "--expires", in_days(days))
        assert code == 1 and "échéance" in said
    assert held() == [ROLE]


def test_dod_9_a_memory_lasts_until_the_end_of_its_day_then_is_listed_apart_and_can_be_extended(desk):
    put("Vaut encore ce soir", expires_at=today())
    gone = put("Campagne finie", expires_at=today() - timedelta(days=1))
    desk.says("/my_memory montre")

    shown = desk.runs("show")[1]
    current, expired = shown.split("Échus")
    assert "Vaut encore ce soir" in current and "Campagne finie" in expired
    assert f"{len('Vaut encore ce soir')} / 4 000" in shown

    code, said = desk.runs("edit", gone, "--text", "Campagne reprise")
    assert code == 1 and "échéance" in said
    assert desk.runs("edit", gone, "--expires", in_days(30))[0] == 0
    assert "Échus" not in desk.runs("show")[1]


def test_dod_9_the_day_ends_at_midnight_in_paris(desk, mocker):
    put("Campagne", expires_at=datetime(2026, 7, 14).date())
    clock = mocker.patch("web.memories.now_local")
    paris = ZoneInfo("Europe/Paris")

    clock.return_value = datetime(2026, 7, 14, 23, 59, tzinfo=paris)
    assert "Échus" not in (desk.says("/my_memory montre") and desk.runs("show")[1])
    clock.return_value = datetime(2026, 7, 15, 0, 1, tzinfo=paris)
    assert "Échus" in desk.runs("show")[1]


def test_dod_9_extending_an_expired_memory_answers_to_the_ceiling_and_removing_it_does_not(desk):
    fill(3900)
    gone = put("x" * 200, expires_at=today() - timedelta(days=1))
    desk.says("/my_memory prolonge")

    code, said = desk.runs("edit", gone, "--expires", in_days(30))
    assert code == 1 and "4 100 / 4 000" in said
    assert desk.runs("remove", gone)[0] == 0


def test_dod_10_memories_are_shown_by_section_with_their_number_and_last_change(desk):
    other = put("Aime le vélo", section="other", at=datetime(2026, 3, 2, 12, tzinfo=ZoneInfo("Europe/Paris")))
    style = put("Tableaux avant graphiques", section="style")
    topics = put("Les candidatures IAE", section="topics")
    work = put("Suit les prescripteurs", section="work")
    who = put(ROLE)
    desk.says("/my_memory montre")

    shown = desk.runs("show")[1]

    titles = ["Qui je suis", "Ce que je fais", "Mes sujets", "Ma façon de travailler", "Autre"]
    assert re.findall(r"^\*\*(.+)\*\*$", shown, re.M) == titles
    numbers = [int(n) for n in re.findall(r"n° (\d+)", shown)]
    assert numbers == [who, work, topics, style, other]
    assert "02/03/2026" in next(line for line in shown.splitlines() if "vélo" in line)


def test_dod_11_the_same_meaning_adds_nothing_and_names_the_memory_that_says_it(desk):
    memory_id = put(ROLE)
    desk.model.return_value = json.dumps({"verdict": "same", "id": memory_id})
    desk.says("/my_memory ajoute")

    for command in ("add", "propose-add"):
        code, said = desk.runs(command, "--section", "who", "--text", "Je m'occupe des données du GIP")
        assert code == 1 and f"n° {memory_id}" in said
    assert held() == [ROLE] and proposals() == []


@pytest.mark.parametrize("command", ["add", "propose-add"])
def test_dod_11_an_overlap_becomes_a_card_that_replaces_the_old_one_with_a_merged_sentence(desk, command):
    memory_id = put(ROLE)
    merged = "Chargée de mission data au GIP, équipe Dora"
    desk.model.return_value = (
        "```json\n" + json.dumps({"verdict": "overlap", "id": memory_id, "merged": merged}) + "\n```"
    )
    desk.says("/my_memory ajoute")

    code, said = desk.runs(command, "--section", "work", "--text", "Travaille dans l'équipe Dora")

    assert code == 0 and json.loads(said)["status"] == "proposed"
    assert held() == [ROLE]
    assert proposals() == [("replace", memory_id, merged, "pending")]


def test_dod_11_a_replacement_is_compared_with_the_others_but_not_with_itself(desk):
    role, topic = put(ROLE), put("Suit les candidatures")
    desk.says("/my_memory corrige")

    assert desk.runs("edit", role, "--text", "Responsable data au GIP")[0] == 0

    asked = desk.model.call_args.args[0]
    assert f"[{topic}] Suit les candidatures" in asked and ROLE not in asked


@pytest.mark.parametrize(
    "answer",
    [
        LLMError("silence"),
        "Conversation factice",
        "{}",
        "[]",
        '{"verdict": "same", "id": 999999}',
        '{"verdict": "overlap", "id": null}',
    ],
)
def test_dod_11_without_a_usable_verdict_only_the_same_text_is_refused(desk, answer):
    memory_id = put(ROLE)
    desk.model.side_effect = [answer.replace("ID", str(memory_id)) if isinstance(answer, str) else answer] * 2
    desk.says("/my_memory ajoute")

    code, said = desk.runs("add", "--section", "who", "--text", f"  {ROLE.upper().replace(' ', '  ')} ")
    assert code == 1 and f"n° {memory_id}" in said
    desk.adds("Tout autre chose")
    assert held() == [ROLE, "Tout autre chose"]


@pytest.mark.parametrize("merged", ["", None, "x" * 301])
@pytest.mark.parametrize("command", ["add", "propose-add"])
def test_dod_11_an_overlap_whose_merged_sentence_does_not_fit_is_refused_not_added(desk, command, merged):
    memory_id = put(ROLE)
    desk.model.return_value = json.dumps({"verdict": "overlap", "id": str(memory_id), "merged": merged})
    desk.says("/my_memory ajoute")

    code, said = desk.runs(command, "--section", "who", "--text", "Responsable data")

    assert code == 1 and f"n° {memory_id}" in said
    assert held() == [ROLE] and proposals() == []


def test_dod_9_dating_or_moving_a_memory_compares_it_to_nothing(desk):
    twin, memory_id = put(ROLE), put(ROLE)
    desk.model.return_value = json.dumps({"verdict": "overlap", "id": twin, "merged": "Autre"})
    desk.says("/my_memory date")

    assert desk.runs("edit", memory_id, "--expires", in_days(30), "--section", "work")[0] == 0

    assert not desk.model.called and proposals() == []


def test_dod_11_a_memory_changed_while_it_was_compared_is_not_replaced(desk):
    memory_id = put(ROLE)
    desk.says("/my_memory ajoute")

    def answer(*_, **__):
        with get_db() as session:
            session.get(Memory, memory_id).text = "Entre-temps"
        return json.dumps({"verdict": "overlap", "id": memory_id, "merged": "Fusion"})

    desk.model.side_effect = answer
    code, said = desk.runs("add", "--section", "who", "--text", "Responsable data")

    assert code == 1 and "recommencer" in said
    assert held() == ["Entre-temps"] and proposals() == []


@pytest.mark.parametrize(
    "text, reason",
    [("", "vide"), ("   ", "vide"), ("x" * 301, "301"), ("une\ndeux", "ligne"), ("une\u2028deux", "ligne")],
)
def test_dod_14_a_memory_is_one_line_of_at_most_300_characters_never_empty(desk, text, reason):
    memory_id = put(ROLE)
    desk.says("/my_memory ajoute")

    for command in (("add", "--section", "who"), ("edit", memory_id), ("propose-add", "--section", "who")):
        code, said = desk.runs(*command, "--text", text)
        assert code == 1 and reason in said
    assert held() == [ROLE] and proposals() == []


def test_dod_14_300_characters_are_accepted(desk):
    desk.says("/my_memory ajoute")
    desk.adds("x" * 300)
    assert held() == ["x" * 300]


def test_an_edit_that_changes_nothing_is_refused(desk):
    memory_id = put(ROLE)
    desk.says("/my_memory modifie")
    assert desk.runs("edit", memory_id)[0] == 1


def test_dod_13_showing_says_that_others_will_see_it_unless_the_conversation_is_only_theirs(desk):
    conv = desk.says("/my_memory montre")
    warning = "D'autres personnes peuvent lire cette conversation"
    assert warning in desk.runs("show")[1]

    store.update_conversation(conv, access=access.RESTRICTED)
    assert warning not in desk.runs("show")[1]
