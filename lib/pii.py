"""Détection et anonymisation de données personnelles dans du texte libre."""

import re

NIR_PLACEHOLDER = "[NIR-ANONYMISÉ]"
# NIR = 13-digit body (a letter in Corsica: 2A, 2B) + 2-digit INSEE key, often written with spaces/dots/dashes.
# The lookahead tries every digit as a start: a NIR may follow a date or another number.
NIR_CANDIDATE = re.compile(r"(?=([1-8](?:[ .\-]{0,9}[0-9]){5}[ .\-]{0,9}[0-9ABab](?:[ .\-]{0,9}[0-9]){8}))")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")

__all__ = ["EMAIL", "NIR_PLACEHOLDER", "is_valid_nir", "redact_nir"]


def is_valid_nir(digits: str) -> bool:
    """True if 15 digits form a NIR whose INSEE check key matches; Corsica's 2A and 2B count as 19 and 18."""
    if len(digits) == 15 and digits[5] == "2":
        digits = digits[:5] + {"A": "19", "B": "18"}.get(digits[6].upper(), digits[5:7]) + digits[7:]
    if len(digits) != 15 or digits[0] not in "12345678":
        return False
    try:
        return int(digits[13:]) == 97 - (int(digits[:13]) % 97)
    except ValueError:
        return False


def redact_nir(text: str) -> str:
    """Blank every valid NIR in text. Key validation keeps phone/order numbers untouched."""
    if not text:
        return text
    spans = []
    for match in NIR_CANDIDATE.finditer(text):
        start, end = match.span(1)
        if end - start > 24 or not is_valid_nir(re.sub(r"[ .\-]", "", match[1])):
            continue
        # Why: a chance match can overlap the real NIR; blanking only the first would leave the rest readable.
        if spans and start < spans[-1][1]:
            start = spans.pop()[0]
        spans.append((start, end))
    kept_from = [0, *(end for _, end in spans)]
    kept_to = [*(start for start, _ in spans), len(text)]
    return NIR_PLACEHOLDER.join(text[a:b] for a, b in zip(kept_from, kept_to, strict=True))
