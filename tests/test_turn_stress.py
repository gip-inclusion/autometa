"""Le juge de l'épreuve des tours : ce qu'il compte comme promesse rompue quand plusieurs personnes écrivent."""

import pytest

from benchmarks.turn_stress import Sent, Talk, judge

OWNER, REMOVED, WRITER = "owner@example.org", "removed@example.org", "writer@example.org"


def question(token: str) -> dict:
    return {"type": "user", "content": token}


def answer(token: str, name: str) -> dict:
    return {"type": "assistant", "content": f"Réponse factice : {token} (au nom de {name})"}


def state(messages: list[dict], returned: list[tuple[str, str]]) -> dict:
    kept = [{"content": token, "reader": reader} for token, reader in returned]
    return {"is_running": False, "messages": messages, "queue": [], "returned": kept}


THREAD = [
    question("t0"),
    {"type": "member_left", "content": REMOVED},
    answer("t0", OWNER),
    question("t2"),
    question("t3"),
    answer("t3", WRITER),
]


@pytest.mark.parametrize(
    "messages,returned,broken",
    [
        (THREAD, [("t1", REMOVED)], []),
        ([*THREAD, question("t1"), answer("t1", REMOVED)], [], ["removed_writer_ran", "queued_not_returned"]),
        (THREAD, [("t1", WRITER)], ["returned_to_wrong_author"]),
        ([*THREAD[:3], question("t3"), question("t2"), answer("t2", WRITER)], [("t1", REMOVED)], ["order_broken"]),
        ([*THREAD[:5], answer("t3", OWNER)], [("t1", REMOVED)], ["wrong_identity"]),
        (THREAD, [], ["lost_message", "queued_not_returned"]),
    ],
)
def test_judge_counts_the_promises_broken_between_several_writers(messages, returned, broken):
    talk = Talk("conv", OWNER)
    talk.sent = [
        Sent("t0", "started", "answered", 0, OWNER, 1),
        Sent("t1", "queued", "removed", 2, REMOVED, 3),
        Sent("t2", "queued", "sent", 2, WRITER, 3),
        Sent("t3", "queued", "sent", 4, WRITER, 5),
    ]
    assert sorted(set(judge(talk, state(messages, returned)))) == sorted(broken)
