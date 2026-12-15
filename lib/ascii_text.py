"""Accent-free forms of a French text, for matching names and building slugs."""

import re
import unicodedata

__all__ = ["fold", "slug"]


def fold(text: str) -> str:
    """The text in ASCII: accents dropped, characters with no ASCII form removed."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def slug(text: str) -> str:
    """The text as lowercase ASCII letters, digits and single dashes; empty if none is left."""
    return re.sub(r"[^a-z0-9]+", "-", fold(text).lower()).strip("-")
