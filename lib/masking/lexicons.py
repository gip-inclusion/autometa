"""Public word lists that tell a name from an ordinary word or a town (sources in data/README.md)."""

import functools
import unicodedata
from pathlib import Path

DATA = Path(__file__).parent / "data"


def fold(text: str) -> str:
    """Lower case without accents; unlike lib.ascii_text, letters of other alphabets stay."""
    decomposed = unicodedata.normalize("NFD", text.lower().replace("’", "'"))
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def read(name: str) -> frozenset[str]:
    return frozenset((DATA / f"{name}.txt").read_text(encoding="utf-8").splitlines())


@functools.cache
def first_names() -> frozenset[str]:
    return read("first_names")


@functools.cache
def words() -> frozenset[str]:
    """Common words with their plain plural and feminine forms."""
    return frozenset(word + ending for word in read("words") for ending in ("", "s", "e", "es"))


@functools.cache
def towns() -> frozenset[str]:
    return read("towns")
