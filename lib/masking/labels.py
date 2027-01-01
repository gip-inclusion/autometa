"""What stands in a text for a user's data: enough to follow a person and to spot a mistake, not to know who they are."""

import re

from lib.pii import is_valid_nir

from . import patterns as p

# How many digits such a number has; another count is worth showing, as it may not be one.
USUAL_DIGITS = {
    "téléphone": range(10, 14),
    "date de naissance": range(6, 9),
    "n° de sécurité sociale": range(12, 16),
    "n° de PASS": (12,),
    "identifiant France Travail": range(7, 12),
    "titre de séjour": (10,),
}


def initials(words: tuple[str, ...]) -> str:
    """« T. M. »; nothing in a script without capitals, where one sign can be a whole name."""
    first = [word[0].upper() for word in words if word[0].upper() != word[0].lower()]
    return " ".join(f"{letter}." for letter in first[:3])


def shape(kind: str, value: str) -> str:
    """« , 5 chiffres » when the value does not look like what it was taken for."""
    digits = sum(char.isdigit() for char in value)
    has_letters = re.search(r"[^\W\d_]", value)
    usual = USUAL_DIGITS.get(kind, () if kind == "identifiant" else (digits,))
    return "" if has_letters or digits in usual else f", {digits} chiffres"


def is_told(kind: str, text: str, start: int, end: int, is_users: bool) -> bool:
    """Whether the text, or the number itself, says that it is a user's, beyond its looks."""
    before, value = text[max(0, start - 45) : start], text[start:end]
    if kind == "date de naissance":
        return is_users or bool(p.BIRTH_CLUE.search(before))
    if kind == "n° de PASS":
        return value.startswith("99999") or "pass" in before.lower()
    if kind == "n° de sécurité sociale":
        return is_valid_nir(re.sub(r"[^\dAB]", "", value)) or bool(p.NIR_CLUE.search(before))
    if kind == "téléphone":
        return is_users or bool(p.USER_PHONE_CLUE.search(before))
    return True


def label(name: str, number: str, kind: str = "", is_doubtful: bool = False) -> str:
    """« T. M. [USAGER 1] », « [USAGER 1 · téléphone] », « [USAGER ? · n° de PASS · doute] »."""
    notes = "".join(f" · {note}" for note in (kind, "doute" if is_doubtful else "") if note)
    return f"{name} [USAGER{number and ' '}{number}{notes}]".strip()
