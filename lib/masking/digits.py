"""Gives each run of digits in a text to one kind of number, so two neighbouring numbers never mix."""

import re
from collections.abc import Iterator
from typing import NamedTuple

from lib.pii import is_valid_nir

from . import patterns as p


class Number(NamedTuple):
    start: int
    end: int
    kind: str
    match: re.Match
    weight: float


def overlapping(pattern: re.Pattern, text: str) -> Iterator[re.Match]:
    """Every match, nested ones included: one per starting position."""
    position = 0
    while match := pattern.search(text, position):
        yield match
        position = match.start() + 1


def is_luhn(number: str) -> bool:
    doubled = (int(digit) * (2 if rank % 2 == 0 else 1) for rank, digit in enumerate(number))
    return sum(value - 9 if value > 9 else value for value in doubled) % 10 == 0


def candidates(text: str, in_siret_field: bool) -> Iterator[Number]:
    """Every way each number can be read, weighted per digit."""

    def number(match: re.Match, kind: str, weight: float, group: int = 0) -> Number:
        digits = sum(char.isdigit() for char in match[group])
        return Number(match.start(group), match.end(group), kind, match, digits * weight)

    def before(match: re.Match, size: int) -> str:
        return text[max(0, match.start() - size) : match.start()]

    for match in overlapping(p.IBAN, text):
        yield number(match, "IBAN", 3)
    for match in overlapping(p.AMOUNT, text):
        yield number(match, "montant", 3)
    for match in p.UUID.finditer(text):
        yield number(match, "identifiant", 9)
    if not in_siret_field:
        for pattern in (p.NIR, p.NIR_WITHOUT_KEY):
            for match in overlapping(pattern, text):
                digits = re.sub(r"[^\dAB]", "", match[1])
                month = int(digits[3:5])
                clue = p.NIR_CLUE.search(text[max(0, match.start() - 160) : match.end(1) + 40])
                if not (1 <= month <= 12 or 20 <= month <= 99) or (
                    len(digits) == 13 and not clue and " " not in match[1]
                ):
                    continue
                weight = 2.6 if is_valid_nir(digits) else 1.9 if clue else 1.4
                yield number(match, "n° de sécurité sociale", weight, 1)
        for match in overlapping(p.LONG_NUMBER, text):
            if is_valid_nir(re.sub(r"[ .\-]", "", match[0])):
                yield number(match, "n° de sécurité sociale", 1.9)
    for match in overlapping(p.SIRET, text):
        if is_luhn(re.sub(r"\D", "", match[1])) or p.SIRET_CLUE.search(before(match, 12)):
            yield number(match, "SIRET", 2.4, 1)
    for match in overlapping(p.PASS, text):
        yield number(match, "n° de PASS", 2.5 if match[0].startswith("99999") else 1.7)
    for match in p.PASS_AFTER_WORD.finditer(text):
        yield number(match, "n° de PASS", 1.9, 1)
    for match in p.PASS_IN_PIECES.finditer(text):
        yield number(match, "n° de PASS", 1.5)
    for match in p.PHONE_IN_PIECES.finditer(text):
        yield number(match, "téléphone", 1.4)
    for match in () if in_siret_field else p.NIR_IN_PIECES.finditer(text):
        clue = p.NIR_CLUE.search(text[max(0, match.start() - 160) : match.end() + 40])
        if is_valid_nir(re.sub(r"[^\dAB]", "", match[0])) or clue:
            yield number(match, "n° de sécurité sociale", 1.8)
    for match in p.RESIDENCE_PERMIT.finditer(text):
        yield number(match, "titre de séjour", 2.6, 1)
    for match in p.JOB_SEEKER_ID.finditer(text):
        yield number(match, "identifiant France Travail", 2)
    for match in p.JOB_SEEKER_ID_AFTER_WORD.finditer(text):
        yield number(match, "identifiant France Travail", 2.1, 1 if match[1] else 2)
    for match in overlapping(p.PHONE, text):
        written = p.PHONE_PREFIX.sub("", match[0])
        regular = (
            len(set(re.findall(r"[^\d]+", written))) <= 1
            and [len(group) for group in re.findall(r"\d+", written)] in p.PHONE_GROUPS
        )
        yield number(match, "téléphone", 2 if regular else 1.2)
    for match in overlapping(p.DATE, text):
        weight = 2.3 if p.BORN_JUST_BEFORE.search(before(match, 25)) else 2 if p.LONG_YEAR.search(match[0]) else 0.5
        yield number(match, "date de naissance", weight)
    for match in p.BIRTH_WITHOUT_SEPARATOR.finditer(text):
        yield number(match, "date de naissance", 2.3, 1)


def heaviest(found: list[Number]) -> list[Number]:
    """The numbers that do not overlap and weigh the most together."""
    # Why: a phone number then wins over the two-digit date it contains, and neighbours keep their own digits.
    found = sorted(found, key=lambda number: number.end)
    best: list[tuple[float, tuple]] = [(0, ())]
    for rank, number in enumerate(found):
        previous = next((q for q in range(rank, 0, -1) if found[q - 1].end <= number.start), 0)
        taken = (best[previous][0] + number.weight, (rank, best[previous][1]))
        best.append(max(taken, best[-1], key=lambda option: option[0]))
    chosen, rest = [], best[-1][1]
    while rest:
        chosen.append(found[rest[0]])
        rest = rest[1]
    return chosen[::-1]


def split_numbers(text: str, in_siret_field: bool = False) -> list[Number]:
    chosen = heaviest(list(candidates(text, in_siret_field)))
    edges = {number.start for number in chosen} | {number.end for number in chosen}

    def inside_a_longer_number(number: Number) -> bool:
        """A short date glued by its own separator to digits nothing else explains."""
        if (
            number.kind != "date de naissance"
            or re.search(r"(?:19|20)\d\d|[a-zé]", number.match[0])
            or p.BORN_JUST_BEFORE.search(text[max(0, number.start - 25) : number.start])
        ):
            return False
        before = re.search(r"\d([ .\-/])$", text[: number.start][-2:])
        after = re.match(r"([ .\-/])\d", text[number.end :])
        return bool((before and number.start - 1 not in edges) or (after and number.end + 1 not in edges))

    return [number for number in chosen if not inside_a_longer_number(number)]


def is_birth_date(text: str, number: Number) -> bool:
    """A date is a birth date if a clue says so, or if it is old enough and does not date an act."""
    match = number.match
    if match.re is p.BIRTH_WITHOUT_SEPARATOR:
        return True
    year = int(match[1] or match[2] or match[3])
    if year <= 99:
        year += 1900 if year > 27 else 2000
    start = number.start
    if p.BORN_JUST_BEFORE.search(text[max(0, start - 25) : start]) and year <= 2015:
        return True
    if p.DATED_ACT.search(text[max(0, start - 30) : start]):
        return False
    if year <= 2015 and p.BIRTH_CLUE.search(text[max(0, start - 45) : start]):
        return True
    return year <= 2010 and bool(p.LONG_YEAR.search(match[0]) or p.BIRTH_CLUE.search(text[max(0, start - 400) : start]))
