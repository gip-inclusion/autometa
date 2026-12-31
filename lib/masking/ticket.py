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
        """New names are looked for in sentences and in what the requester typed in the form."""
        typed = self.kind.startswith("field:") and self.author == "requester"
        return self.kind in ("subject", "message") or (typed and self.kind not in p.FIELDS_WITHOUT_USERS)


@dataclass(frozen=True)
class Requester:
    """What Zendesk knows of the person who opened the ticket; type is the form's (candidat, employeur_siae…)."""

    name: str = ""
    email: str = ""
    type: Optional[str] = None

    @property
    def role(self) -> Optional[Role]:
        """None when nothing proves either: the person is then masked."""
        if self.type:
            return "user" if self.type == "candidat" else "professional"
        domain = self.email.split("@")[-1]
        # Why: the team opens tickets for users from its own addresses.
        if p.OWN_DOMAIN.search(domain):
            return None
        if p.CONSUMER_DOMAIN.match(domain):
            return "user"
        return "professional" if p.ORGANISATION_DOMAIN.search(domain) else None


class Found(NamedTuple):
    """A person's name as the model sees it, with its confidence and what it makes of their role."""

    start: int
    end: int
    score: float
    user: float = 0
    professional: float = 0


class Span(NamedTuple):
    start: int
    end: int
    label: str


def pieces(text: str, size: int = 900) -> Iterator[tuple[int, str]]:
    """Cuts at line ends, else at spaces, with each piece's position; a short last line is read again with the next."""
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
        last_line = text.rfind("\n", start, end - 1) + 1
        # Why: a name written over two lines must be whole in one piece.
        is_short = end < len(text) and text[end - 1] == "\n" and start < last_line and end - last_line < 80
        start = last_line if is_short else end
