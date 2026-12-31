"""What the masking of a ticket takes and gives: its texts, its requester, the names found and what replaces them."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal, NamedTuple, Optional

from . import patterns as p

Role = Literal["user", "professional"]


@dataclass(frozen=True)
class Zone:
    """One text of a ticket: subject, message, attachment or field:<title>, by requester, support, note or other."""

    kind: str
    author: str
    text: str

    @property
    def reads_names(self) -> bool:
        """New names are looked for in sentences; fields and file names only show the names found there."""
        return self.kind in ("subject", "message")


@dataclass(frozen=True)
class Requester:
    """What Zendesk knows of the person who opened the ticket; type is the form's (candidat, employeur_siae…)."""

    name: str = ""
    email: str = ""
    type: Optional[str] = None

    @property
    def role(self) -> Optional[Role]:
        if self.type:
            return "user" if self.type == "candidat" else "professional"
        domain = self.email.split("@")[-1]
        if p.CONSUMER_DOMAIN.match(domain):
            return "user"
        return "professional" if domain and not p.OWN_DOMAIN.search(domain) else None


class Found(NamedTuple):
    """A person's name as the model sees it, with its confidence."""

    start: int
    end: int
    score: float


class Span(NamedTuple):
    start: int
    end: int
    label: str


def pieces(text: str, size: int = 900) -> Iterator[tuple[int, str]]:
    """Cuts at line ends, else at spaces, and keeps each piece's position."""
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            cut = text.rfind("\n", start + 200, end)
            if cut < 0:
                cut = text.rfind(" ", start + 200, end)
            if cut > 0:
                end = cut + 1
        if text[start:end].strip():
            yield start, text[start:end]
        start = end
