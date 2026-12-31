"""Finds the personal data of users in a ticket; who is who is decided on the whole ticket at once."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal, NamedTuple, Optional

from . import patterns as p
from .digits import is_birth_date, split_numbers
from .lexicons import first_names, fold, towns, words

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


# Why: identity, not equality, tells two people or two mentions apart: they may well hold the same values.
@dataclass(eq=False)
class Mention:
    zone: int
    start: int
    end: int
    words: tuple[str, ...]
    source: str
    professional: float = 0
    user: float = 0
    person: Optional[Person] = None


@dataclass(eq=False)
class Person:
    words: set[str]
    mentions: list[Mention] = field(default_factory=list)
    professional: float = 0
    user: float = 0
    # Why: a bare « Jessica » in a ticket about two of them is a user's name, but naming either one would be a guess.
    is_ambiguous: bool = False

    @property
    def is_user(self) -> bool:
        """In doubt, the person is masked."""
        return self.user >= self.professional


class Address(NamedTuple):
    zone: int
    start: int
    end: int
    role: Optional[Role]
    person: Optional[Person]


class Hit(NamedTuple):
    start: int
    end: int
    kind: str
    person: Optional[Person]


def name_words(text: str) -> tuple[str, ...]:
    found = (fold(word).strip("'-.") for word in re.findall(r"[^\W\d_]+(?:['’\-][^\W\d_]+)*", text))
    return tuple(word for word in found if word and word not in p.PARTICLES)


def is_same_word(a: str, b: str) -> bool:
    """Two spellings of one word, one typing mistake apart at most."""
    a, b = re.sub(r"[-']", "", a), re.sub(r"[-']", "", b)
    if a == b:
        return True
    if min(len(a), len(b)) < 5 or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        gaps = [rank for rank in range(len(a)) if a[rank] != b[rank]]
        swapped = len(gaps) == 2 and gaps[1] == gaps[0] + 1 and a[gaps[0]] == b[gaps[1]] and a[gaps[1]] == b[gaps[0]]
        return len(gaps) == 1 or swapped
    short, long = sorted((a, b), key=len)
    return any(short == long[:rank] + long[rank + 1 :] for rank in range(len(long)))


def match_strength(mention: tuple[str, ...], person: set[str]) -> float:
    """How well a mention can name a person; 0 if it cannot."""
    full = [word for word in mention if len(word) > 1]
    initials = [word for word in mention if len(word) == 1]
    parts = {part for word in person for part in [word, *word.split("-")]}
    shared = [word for word in full if any(is_same_word(word, part) for part in parts)]
    if full and len(shared) == len(full):
        rest = [word for word in person if not any(is_same_word(own, word) for own in full)]
        if all(any(word[0] == initial for word in rest) for initial in initials):
            return len(full) + 0.5
        return len(full) - (3 if any(len(word) > 1 for word in rest) else 0)
    if len(shared) >= 2:
        return len(shared)
    person_full = [word for word in person if len(word) > 1]
    if shared and all(any(is_same_word(own, word) for own in full) for word in person_full):
        others = [word for word in full if word not in shared]
        return float(all(any(word[0] == initial for word in others) for initial in person if len(initial) == 1))
    if not full and len(initials) >= 2:
        same = sorted(initials) == sorted(word[0] for word in person)[: len(initials)]
        return float(same and len(person) == len(initials))
    return 0


def trim_name(text: str, start: int, end: int) -> tuple[int, int]:
    """Drops the title, punctuation and ordinary words at both ends of a mention."""
    start += p.LEADING_TITLE.match(text[start:end]).end()
    while True:
        found = list(re.finditer(r"[^\s,;:()|«»\"/\n<>\[\]]+", text[start:end]))
        if not found:
            return start, start
        first, last = found[0], found[-1]
        head = fold(first[0]).strip(".'")
        if p.ELISION.match(head):
            start += first.end()
        elif head in p.NOT_NAMES and not (
            head in p.PARTICLES
            and first[0][0].isupper()
            and len(found) > 1
            and fold(found[1][0]) not in p.NOT_NAMES
            and found[1][0][0].isupper()
        ):
            start += first.end()
        elif fold(last[0]).strip(".'") in p.NOT_NAMES:
            end = start + last.start()
        else:
            end = start + last.end()
            if text[end - 1] == "." and len(last[0]) > 2:
                end -= 1
            return start + first.start(), end


def folded_in_place(text: str) -> str:
    """The folded text when every position still matches the original, else only its lower case."""
    folded = fold(text)
    return folded if len(folded) == len(text) else text.lower()


class Ticket:
    def __init__(
        self, zones: list[Zone], requester: Requester, names: Optional[list[list[Found]]], staff: list[str]
    ) -> None:
        self.zones = zones
        self.requester = requester
        self.names = names
        self.staff = [set(name_words(name)) for name in staff]
        self.requester_role = requester.role
        self.organisations = {
            fold(zone.text) for zone in zones if zone.kind == "field:Nom structure" and len(zone.text) > 4
        }
        self.mentions: list[Mention] = []
        self.people: list[Person] = []
        self.addresses: list[Address] = []
        self.hits: list[list[Hit]] = [[] for _ in zones]
        self.professional_phones: set[str] = set()

    def mask(self) -> list[list[Span]]:
        for rank, zone in enumerate(self.zones):
            if zone.reads_names:
                for start, end, source in self.name_candidates(rank, zone.text):
                    self.add_mention(rank, start, end, source)
        for mention in self.mentions:
            self.weigh(mention)
        self.group()
        self.find_emails()
        self.split_near_homonyms()
        for rank in range(len(self.zones)):
            self.find_numbers(rank)
        self.spread_names()
        for address in self.addresses:
            if address.role == "user" or (address.role is None and address.person.is_user):
                person = address.person if address.person and address.person.is_user else None
                self.hits[address.zone].append(Hit(address.start, address.end, "courriel", person))
        return self.label()

    def name_candidates(self, rank: int, text: str) -> Iterator[tuple[int, int, str]]:
        """Where a name may be written: form lines, titles, known first names, roles, tables, then the model."""
        for match in p.FORM_LINE.finditer(text):
            value = re.split(r"\s*[,;(|]|\s-\s|\s–\s|<", match[2])[0]
            heading, found = fold(match[1]), name_words(value)
            named = "nom" in heading or (
                found
                and (any(word in first_names() for word in found) or value.isupper())
                and not p.ORGANISATION_WORD.search(value.split()[0] + " ")
            )
            if (
                named
                and 0 < len(found) <= 6
                and "structure" not in heading
                and "organi" not in heading
                and not re.search(r"\d", value)
            ):
                yield match.start(2), match.start(2) + len(value), "form"
        for match in p.TITLED_NAME.finditer(text):
            yield match.start(1), match.end(1), "title"
        for match in p.TITLED_LOWER_CASE_NAME.finditer(text):
            found = name_words(match[1])
            rare = [word for word in found if word not in words() and word not in p.NOT_NAMES]
            if rare and found[0] in rare:
                size = len(match[1]) if len(rare) == len(found) else len(match[1].split()[0])
                yield match.start(1), match.start(1) + size, "title"
        yield from self.known_first_names(text)
        for match in p.NAME_AFTER_ROLE.finditer(text):
            found = name_words(match[1])
            if len(found) == 1 and found[0] in first_names() and found[0] not in words() and found[0] not in towns():
                yield match.start(1), match.end(1), "role"
        for line in re.finditer(r"[^\n]+", text):
            cells = [(line.start() + c.start(), line.start() + c.end()) for c in re.finditer(r"[^|]+", line[0])]
            if len(cells) >= 3 and re.search(r"\d{2}[/.]\d{2}|\d{12}", line[0]):
                for start, end in cells[:2]:
                    cell = text[start:end]
                    if cell.strip() and not re.search(r"\d", cell) and len(cell.split()) <= 4:
                        yield start, end, "table"
        for name in self.names[rank] if self.names else []:
            if name.score < 0.5:
                continue
            start, end = trim_name(text, name.start, name.end)
            for part in re.finditer(r"[^\n|;]+", text[start:end]):
                found = name_words(part[0])
                if len(found) == 1 and found[0] in words():
                    shouted = len(found[0]) > 1 and text[start:end].isupper() and found[0] not in first_names()
                    if part[0][:1].islower() or shouted:
                        continue
                yield start + part.start(), start + part.end(), "model"

    def known_first_names(self, text: str) -> Iterator[tuple[int, int, str]]:
        """Runs of capitalised words that hold a known first name, or an initial and an uncommon word."""
        for match in p.FULL_NAME.finditer(text):
            start, end = match.span()
            found = name_words(match[0])
            if any(word in p.NOT_NAMES or p.ELISION.match(word) for word in found):
                start, end = trim_name(text, start, end)
                found = name_words(text[start:end])
                if any(word in p.NOT_NAMES for word in found):
                    continue
            full = [word for word in found if len(word) > 1]
            if len(found) < 2 or not full:
                continue
            known = any(word.split("-")[0] in first_names() for word in full)
            uncommon = any(word not in words() for word in full)
            initial = len(found) == 2 and len(full) == 1 and uncommon and re.search(r"\b[A-Z]\.", text[start:end])
            if (known and len(found) <= 5 and (uncommon or len(full) == 2)) or initial:
                yield start, end, "first name"

    def add_mention(self, rank: int, start: int, end: int, source: str) -> None:
        text = self.zones[rank].text
        start, end = trim_name(text, start, end)
        if end - start < 2:
            return
        if particle := p.CAPITALISED_PARTICLE.search(text[max(0, start - 8) : start]):
            start -= len(particle[0])
        written = text[start:end]
        if any(match.start() < end and start < match.end() for match in p.EMAIL.finditer(text)):
            return
        if re.search(r"[@/\d]|http", written):
            return
        found = name_words(written)
        if not found or (len(found) == 1 and (len(found[0]) < 2 or found[0] in p.NOT_NAMES)):
            return
        if source != "title" and self.is_organisation(text, start, end, found):
            return
        for mention in self.mentions:
            if mention.zone == rank and mention.start < end and start < mention.end:
                if mention.source == "title" and source == "model" and mention.end >= end:
                    return
                mention.start, mention.end = min(start, mention.start), max(end, mention.end)
                mention.words = name_words(text[mention.start : mention.end])
                return
        self.mentions.append(Mention(rank, start, end, found, source))

    def is_organisation(self, text: str, start: int, end: int, found: tuple[str, ...]) -> bool:
        first = re.sub(r"^[lLdD]['’]", "", text[start:end].split()[0])
        return bool(
            p.ORGANISATION_WORD.search(text[max(0, start - 40) : start])
            or (len(found) > 1 and p.ORGANISATION_WORD.fullmatch(first + " "))
            or self.in_ticket_organisation(text, start, end)
        )

    def in_ticket_organisation(self, text: str, start: int, end: int) -> bool:
        if not self.organisations:
            return False
        folded = folded_in_place(text)
        return any(
            match.start() <= start and end <= match.end()
            for organisation in self.organisations
            for match in re.finditer(re.escape(organisation), folded)
        )

    def weigh(self, mention: Mention) -> None:
        """Adds up what the words around a mention say of the person's role."""
        zone = self.zones[mention.zone]
        text = zone.text
        before, after = text[max(0, mention.start - 70) : mention.start], text[mention.end : mention.end + 70]
        line_start = text.rfind("\n", 0, mention.start) + 1
        line_end = text.find("\n", mention.end)
        line = text[line_start : line_end if line_end >= 0 else len(text)]
        written = text[mention.start : mention.end]
        alone = fold(line).strip(" .,-*") == fold(written).strip(" .,-*")
        rest = text[mention.end :].strip()
        titled = p.TITLE_JUST_BEFORE.search(before)
        by_support = zone.author in ("support", "note")

        if p.USER_BEFORE.search(before):
            mention.user += 3
        if p.USER_AFTER.search(after):
            mention.user += 1 if p.VERB.search(after) else 3
        if p.PROFESSIONAL_BEFORE.search(before):
            mention.professional += 3
        if p.PROFESSIONAL_AFTER.search(after):
            if p.VERB.search(after):
                mention.professional += 1
            elif zone.author != "requester" or not p.CONTRACT_NEARBY.search(after.split("\n")[0]):
                mention.professional += 3
        if p.INSTITUTION_AFTER.search(after):
            mention.professional += 2
        email = p.EMAIL.search(after[:60])
        consumer = bool(email and p.CONSUMER_DOMAIN.match(p.AT.split(email[0])[-1]))
        if email and "\n\n" not in after[: email.start()]:
            if consumer:
                mention.user += 4
            elif not p.OWN_ADDRESS.search(email[0]):
                mention.professional += 3
        if p.MAIL_HEADER.match(line):
            mention.professional += 0 if consumer else 3
        elif zone.kind == "subject":
            mention.user += 1.5
        if by_support and not titled and any(set(mention.words) <= member for member in self.staff):
            mention.professional += 6
        if zone.author == "support":
            if len(rest) < 60 and not titled and (alone or line.startswith(written)):
                mention.professional += 6
            if p.SUPPORT_GREETING.match(text[line_start : mention.start]):
                if self.requester_role == "user":
                    mention.user += 5
                else:
                    mention.professional += 4
        elif zone.kind == "message" and self.is_signature(mention, text, line_start, alone, titled, rest):
            if self.requester_role == "user":
                mention.user += 4
            elif self.requester_role == "professional" and not re.match(r"\s*(?:[-–|:]|n[ée]e?)", after[:3]):
                mention.professional += 3
            else:
                mention.professional += 1
        if p.SENT_BY.search(before):
            mention.professional += 1
        if zone.author in ("requester", "other"):
            greeted = p.GREETING_JUST_BEFORE.search(before) and re.match(r"\s*[,.!\n]|\s*$", after)
            if greeted and self.requester_role != "user":
                mention.professional += 3
            if p.CLOSING_JUST_BEFORE.search(before):
                self.add_weight(mention, 3)
        if mention.source in ("form", "table"):
            self.weigh_heading(mention, text, line, line_start)

    def add_weight(self, target: Mention | Person, weight: float) -> None:
        """Counts for the requester's own role."""
        if self.requester_role == "user":
            target.user += weight
        else:
            target.professional += weight

    def is_signature(
        self, mention: Mention, text: str, line_start: int, alone: bool, titled: Optional[re.Match], rest: str
    ) -> bool:
        if fold(text).strip(" .!\n") == fold(text[mention.start : mention.end]).strip(" ."):
            return False
        if len(rest) >= 260 or titled or not (alone or not text[line_start : mention.start].strip()):
            return False
        line_before = text[:line_start].rstrip().rsplit("\n", 1)[-1]
        return bool(
            p.CLOSING.search(line_before)
            or not rest
            or p.EMAIL.search(rest)
            or p.PHONE.search(rest)
            or p.JOB_JUST_AFTER.match(rest)
        )

    def weigh_heading(self, mention: Mention, text: str, line: str, line_start: int) -> None:
        """In a form or a table, the heading above or beside the name tells the role."""
        own = p.FORM_LINE.match(line)
        heading = own[1] if own else ""
        role = (
            "user"
            if p.USER_HEADING.search(heading)
            else "professional"
            if p.PROFESSIONAL_HEADING.search(heading)
            else None
        )
        for above in reversed(text[:line_start].split("\n")[-9:]) if not role else ():
            title = above.strip(" :*-•")
            statement = title.lower().startswith("l'employeur atteste")
            if (
                p.PROFESSIONAL_HEADING.search(title)
                and (len(title) < 90 or statement)
                and not re.search(r"d[ée]clar[ée] par", title)
            ):
                role = "professional"
                break
            if p.USER_HEADING.search(title) and len(title) < 90:
                role = "user"
                break
        if mention.source == "table" or (not role and self.requester_role == "user"):
            role = "user"
        if role == "user":
            mention.user += 4
        elif role == "professional":
            mention.professional += 4
        else:
            mention.user += 1.5

    def group(self) -> None:
        """Gathers the mentions of one person, longest names first."""
        name = self.requester.name
        own = set(name_words(name)) if name and "@" not in name else set()
        if own and not own & p.NOT_NAMES:
            requester = Person(own)
            self.add_weight(requester, 12)
            self.people.append(requester)
        for block in sorted(self.blocks(), key=lambda block: -len({w for m in block for w in m.words if len(w) > 1})):
            self.assign(block)

    def blocks(self) -> list[list[Mention]]:
        """Mentions that spell one name over two lines or cells stay together."""
        ordered = sorted(self.mentions, key=lambda mention: (mention.zone, mention.start))
        previous: dict[Mention, Mention] = {}
        for one, two in zip(ordered, ordered[1:]):
            if one.zone == two.zone and self.is_continued(one, two):
                previous[two] = one
        blocks: dict[Mention, list[Mention]] = {}
        for mention in ordered:
            head = mention
            while head in previous:
                head = previous[head]
            blocks.setdefault(head, []).append(mention)
        return list(blocks.values())

    def is_continued(self, one: Mention, two: Mention) -> bool:
        zone = self.zones[one.zone]
        between = zone.text[one.end : two.start]
        if one.source == two.source == "form" and between.count("\n") <= 1:
            if len(one.words) + len(two.words) <= 6 and "nom" in fold(between):
                return True
        if one.source == two.source == "table" and "|" in between and "\n" not in between:
            return True
        return bool(
            len(one.words) == len(two.words) == 1
            and re.fullmatch(r"\s*\(\s*|\s*\n\s*", between)
            and not all(fold(zone.text[m.start : m.end]) in first_names() for m in (one, two))
            and zone.author == "requester"
            and one.professional == two.professional == 0
        )

    def assign(self, block: list[Mention]) -> None:
        found = tuple(dict.fromkeys(word for mention in block for word in mention.words))
        professional = sum(mention.professional for mention in block)
        user = sum(mention.user for mention in block)
        strengths = [(match_strength(found, person.words), person) for person in self.people]
        strengths = [(strength, person) for strength, person in strengths if strength > 0]
        if self.requester_role == "user" and not (
            strengths and max(strengths, key=lambda option: option[0])[1] is self.people[0]
        ):
            professional += 2
        if strengths:
            top = max(strength for strength, _ in strengths)
            likely = [person for strength, person in strengths if strength == top]
            if len(likely) > 1 and user != professional:
                likely = [
                    person for person in likely if (person.user - person.professional) * (user - professional) > 0
                ] or likely
            position = (block[0].zone, block[0].start)

            def last_seen(person: Person) -> tuple[int, int]:
                earlier = [(m.zone, m.start) for m in person.mentions if (m.zone, m.start) < position]
                return max(earlier, default=(-1, 0))

            person = max(likely, key=last_seen)
            if len(found) > 1:
                person.words |= {
                    word
                    for word in found
                    if len(word) > 1 and not any(is_same_word(word, known) for known in person.words)
                }
        else:
            person = Person(set(found))
            self.people.append(person)
        for mention in block:
            mention.person = person
            person.mentions.append(mention)
            person.professional += mention.professional
            person.user += mention.user

    def split_near_homonyms(self) -> None:
        """Gives each full spelling its own person: two people one letter apart must never share a number."""
        for person in list(self.people):
            spellings: list[frozenset[str]] = []
            for mention in person.mentions:
                full = frozenset(word for word in mention.words if len(word) > 1)
                if len(full) >= 2 and not any(self.is_other_form(full, known) for known in spellings):
                    spellings.append(full)
            if len(spellings) < 2:
                continue
            either = Person(set(), [], person.professional, person.user, is_ambiguous=True)
            twins = {spelling: Person(set(spelling), [], person.professional, person.user) for spelling in spellings}
            for mention in person.mentions:
                shared = {spelling: len(set(mention.words) & spelling) for spelling in spellings}
                closest = [spelling for spelling, count in shared.items() if count == max(shared.values())]
                mention.person = twins[closest[0]] if len(closest) == 1 else either
            # Why: the first twin stays the person an address or the requester's record already points to.
            first = next(iter(twins.values()))
            for mention in person.mentions:
                mention.person = person if mention.person is first else mention.person
            person.words = first.words
            self.people += [twin for twin in twins.values() if twin is not first]

    def is_other_form(self, one: frozenset[str], two: frozenset[str]) -> bool:
        """The same name written shorter, longer or in another order, but with no letter changed."""
        return len(one & two) == min(len(one), len(two))

    def find_emails(self) -> None:
        """An address follows the person whose name it holds, else its domain."""
        own = self.requester.email.lower()
        for rank, zone in enumerate(self.zones):
            for match in p.EMAIL.finditer(zone.text):
                address = match[0].lower().replace("%40", "@")
                local, domain = p.AT.split(match[0])[:2]
                public = bool(p.CONSUMER_DOMAIN.match(domain))
                role: Optional[Role]
                if address == own and self.requester_role:
                    known = self.people and max(self.people[0].professional, self.people[0].user) >= 12
                    self.addresses.append(
                        Address(
                            rank, match.start(), match.end(), self.requester_role, self.people[0] if known else None
                        )
                    )
                    continue
                person = self.named_in(re.sub(r"[.\-_]", "", fold(local)), public)
                if person and public:
                    person.user += 2
                elif person:
                    person.professional += 2
                role = None if person else "user" if public else "professional"
                if zone.kind == "field:Email et/ou ID candidat" and (role != "professional" or match[0].lower() != own):
                    role = "user"
                    person = person if person and person.is_user else None
                self.addresses.append(Address(rank, match.start(), match.end(), role, person))

    def named_in(self, local: str, public: bool) -> Optional[Person]:
        """The person whose name the local part of an address spells."""
        scores = [
            (sum(len(w) for w in person.words if len(w) >= 3 and re.sub(r"[-']", "", w) in local), person)
            for person in self.people
        ]
        scores = [(score, person) for score, person in scores if score >= 4 or (score == 3 and len(scores) == 1)]
        if not scores:
            return None
        person = max(scores, key=lambda option: option[0])[1]
        if not public and person.is_user and not all(word in local for word in person.words):
            return None
        return person

    def mentions_before(self, rank: int, position: int, distance: int) -> list[Mention]:
        return [m for m in self.mentions if m.zone == rank and m.end <= position and position - m.end < distance]

    def last_person(self, rank: int, position: int, distance: int) -> Optional[Person]:
        near = self.mentions_before(rank, position, distance)
        return max(near, key=lambda mention: mention.end).person if near else None

    def find_numbers(self, rank: int) -> None:
        zone = self.zones[rank]
        text = zone.text
        taken: list[tuple[int, int, str]] = []

        def take(start: int, end: int, kind: str) -> None:
            if kind == "adresse":
                end = min([other for other, _, _ in taken if start < other < end], default=end)
            if not any(a < end and start < b for a, b, _ in taken):
                taken.append((start, end, kind))

        for number in split_numbers(text, zone.kind == "field:SIRET structure"):
            if number.kind in ("SIRET", "montant"):
                continue
            if number.kind == "téléphone" and self.is_professional_phone(rank, number.match):
                continue
            if number.kind == "identifiant":
                person = self.last_person(rank, number.start, 250)
                if person and not person.is_user:
                    continue
            if number.kind == "date de naissance" and not is_birth_date(text, number):
                continue
            take(number.start, number.end, number.kind)
        for match in p.ADMIN_USER_ID.finditer(text):
            take(match.start(1), match.end(1), "identifiant")
        for match in p.POSTAL_ADDRESS_LINE.finditer(text):
            take(match.start(1), match.end(1), "adresse")
        for match in p.ADDRESS.finditer(text):
            if self.is_home(rank, match):
                take(match.start(), match.end(), "adresse")
        self.hits[rank] += [Hit(start, end, kind, self.closest_user(rank, start)) for start, end, kind in taken]

    def is_home(self, rank: int, match: re.Match) -> bool:
        zone = self.zones[rank]
        number = match.start() + re.search(r"\d", match[0]).start()
        around = zone.text[max(0, number - 70) : number]
        if p.OFFICE_CLUE.search(around[-45:]):
            return False
        if p.HOME_CLUE.search(around):
            return True
        person = self.last_person(rank, number, 220)
        of_user = person.is_user if person else self.requester_role == "user" and zone.author == "requester"
        return of_user and bool(re.search(r"\d{5}", match[0]))

    def is_professional_phone(self, rank: int, match: re.Match) -> bool:
        zone = self.zones[rank]
        number = re.sub(r"\D", "", match[0])[-9:]
        if number in self.professional_phones:
            return True
        if zone.kind.startswith("field:Num"):
            if self.requester_role == "professional":
                self.professional_phones.add(number)
            return self.requester_role == "professional"
        before = zone.text[max(0, match.start() - 160) : match.start()]
        if p.SWITCHBOARD_CLUE.search(before[-45:]):
            return True
        if p.USER_PHONE_CLUE.search(before[-45:]):
            return False
        by_professional = self.requester_role == "professional"
        if by_professional and zone.author == "requester" and p.OWN_PHONE_CLUE.search(before[-45:]):
            return True
        person = self.last_person(rank, match.start(), 160)
        if person:
            if not person.is_user:
                self.professional_phones.add(number)
            return not person.is_user
        return (
            by_professional
            and len(zone.text) - match.end() < 80
            and not re.search(r"\b(?:il|elle|lui)\b", before[-60:])
        )

    def closest_user(self, rank: int, position: int) -> Optional[Person]:
        """The user named closest before in the zone, else after; failing that, the ticket's only user."""
        here = [m for m in self.mentions if m.zone == rank and m.person.is_user]
        text = self.zones[rank].text
        before = [m for m in here if m.start <= position and text.count("\n", m.end, position) <= 6]
        if before:
            return max(before, key=lambda mention: mention.start).person
        users = [person for person in self.people if person.is_user]
        if len(users) == 1:
            return users[0]
        return min(here, key=lambda mention: mention.start).person if here else None

    def spread_names(self) -> None:
        """Finds the words of a known user everywhere: in lower case, in links, in file names."""
        professional_words = {word for person in self.people if not person.is_user for word in person.words}
        user_words: dict[str, Person] = {}
        for person in self.people:
            if person.is_user:
                for word in person.words:
                    for part in {word, *word.split("-")}:
                        if len(part) >= 3 and part not in p.NOT_NAMES:
                            other = user_words.get(part, person)
                            user_words[part] = person if other is person else Person(set(), is_ambiguous=True)
        for mention in self.mentions:
            if mention.person.is_user:
                self.hits[mention.zone].append(Hit(mention.start, mention.end, "nom", mention.person))
        for rank, zone in enumerate(self.zones):
            if zone.kind == "field:Nom structure":
                continue
            in_file_name = zone.kind == "attachment"
            word_pattern = r"[^\W\d_]+" if in_file_name else r"[^\W\d_]+(?:['’\-][^\W\d_]+)*"
            for match in re.finditer(word_pattern, zone.text):
                word = fold(match[0])
                person = user_words.get(word) or self.misspelt_user(match[0], word, user_words, professional_words)
                if not person or self.is_covered(rank, match.start(), match.end()):
                    continue
                if not in_file_name and (word in professional_words or not self.is_name_here(zone.text, match, word)):
                    continue
                start = match.start() - self.particle_size(zone.text, match, word, person, in_file_name)
                self.hits[rank].append(Hit(start, match.end(), "nom", person))

    def misspelt_user(
        self, written: str, word: str, user_words: dict[str, Person], professional_words: set[str]
    ) -> Optional[Person]:
        if len(word) < 6 or not written[0].isupper():
            return None
        if word in words() or word in professional_words or word in first_names():
            return None
        return next(
            (person for known, person in user_words.items() if len(known) >= 6 and is_same_word(word, known)), None
        )

    def is_covered(self, rank: int, start: int, end: int) -> bool:
        spans = [(hit.start, hit.end) for hit in self.hits[rank]]
        spans += [(mention.start, mention.end) for mention in self.mentions if mention.zone == rank]
        spans += [(address.start, address.end) for address in self.addresses if address.zone == rank]
        return any(a <= start and end <= b for a, b in spans)

    def is_name_here(self, text: str, match: re.Match, word: str) -> bool:
        """A user's name that is also a word or a town counts only where it is written as a name."""
        start = match.start()
        if word in words() or word in towns():
            if not match[0][0].isupper():
                return False
            if word in towns() and p.TOWN_CLUE.search(text[max(0, start - 12) : start]):
                return False
            sentence_start = re.search(r"(?:^|[.!?\n:]\s*)$", text[:start][-4:])
            if word in words() and sentence_start and not match[0].isupper():
                return False
        if p.ORGANISATION_WORD.search(text[max(0, start - 40) : start]):
            return False
        return not self.in_ticket_organisation(text, start, match.end())

    def particle_size(self, text: str, match: re.Match, word: str, person: Person, in_file_name: bool) -> int:
        """How many characters before the word belong to the name: « de la », or an initial in a file name."""
        size = 0
        particles = p.PARTICLES_JUST_BEFORE.search(text[max(0, match.start() - 40) : match.start()])
        if particles and particles[0][0].isupper():
            full = fold(particles[0]).strip() + " " + word
            if any(full in fold(self.zones[m.zone].text[m.start : m.end]) for m in person.mentions):
                size = len(particles[0])
        if in_file_name and re.search(r"(?:^|[_\- ])[A-Za-z][_\- ]$", text[: match.start() - size]):
            size += 2
        return size

    def label(self) -> list[list[Span]]:
        """Merges what overlaps and numbers the users in the order of the ticket."""
        numbers: dict[Person, int] = {}
        labelled = []
        for hits in self.hits:
            merged: list[Hit] = []
            for hit in sorted(hits, key=lambda hit: (hit.start, -hit.end)):
                if merged and hit.start < merged[-1].end:
                    merged[-1] = merged[-1]._replace(end=max(hit.end, merged[-1].end))
                else:
                    merged.append(hit)
            spans = []
            for hit in merged:
                known = hit.person and not hit.person.is_ambiguous
                number = numbers.setdefault(hit.person, len(numbers) + 1) if known else "?"
                kind = "" if hit.kind == "nom" else f" · {hit.kind}"
                spans.append(Span(hit.start, hit.end, f"[USAGER {number}{kind}]"))
            labelled.append(spans)
        return labelled


def find_users(
    zones: list[Zone], requester: Requester, names: Optional[list[list[Found]]] = None, staff: list[str] = ()
) -> list[list[Span]]:
    """What to replace in each zone, and by which label; names are the model's, one list per zone."""
    return Ticket(zones, requester, names, staff).mask()


def apply(text: str, spans: list[Span]) -> str:
    for start, end, label in reversed(spans):
        text = text[:start] + label + text[end:]
    return text
