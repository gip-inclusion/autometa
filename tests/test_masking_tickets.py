"""The tickets invented to train the masking model hold nothing real, and say exactly whose each piece of data is."""

import re

from scripts.masking_tickets import invent


def written(tickets, *kinds):
    return [
        zone["text"][start:end]
        for ticket in tickets
        for zone in ticket["zones"]
        for start, end, _, kind in zone["truth"]
        if kind in kinds
    ]


def test_every_piece_of_data_stays_in_the_ranges_kept_for_fiction():
    tickets = invent(seed=1, count=200)

    assert all(email.endswith(".example") for email in written(tickets, "courriel"))
    assert all(re.sub(r"\D", "", phone)[-9:].startswith("63998") for phone in written(tickets, "telephone"))
    assert all(re.sub(r"\D", "", number).startswith("9999999") for number in written(tickets, "pass"))


def test_no_mark_is_left_in_the_texts_and_one_seed_gives_one_set():
    tickets = invent(seed=1, count=200)

    assert not [zone for ticket in tickets for zone in ticket["zones"] if re.search(r"<\w+(:\w+)?>", zone["text"])]
    assert tickets == invent(seed=1, count=200)
