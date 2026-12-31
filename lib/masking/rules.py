"""Finds the personal data of users in a ticket; who is who is decided on the whole ticket at once."""

import re
import unicodedata
from bisect import bisect_left
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import NamedTuple, Optional

from . import patterns as p
from .digits import is_birth_date, split_numbers
from .lexicons import fold, words
from .ticket import Found, Requester, Role, Span, Zone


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
    # Why: « mon salarié X » settles it, whatever else the ticket says.
    is_explicit: bool = False
    # Why: a candidate's Zendesk name is often a nickname; the name they sign with is then the same person.
    is_self: bool = False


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
        return self.user >= self.professional or any(mention.is_explicit for mention in self.mentions)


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


def is_verb(word: str) -> bool:
    """A conjugated form the word list lacks: « Monsieur devait… », « Madame travaille… »."""
    return bool(p.VERB_ENDING.search(word) or word[:-1] + "er" in words())


def name_words(text: str) -> tuple[str, ...]:
    found = (fold(word).strip("'-.") for word in re.findall(r"[^\W\d_]+(?:['’\-][^\W\d_]+)*", text))
    return tuple(word for word in found if word and word not in p.PARTICLES)


def is_same_word(a: str, b: str) -> bool:
    """Two spellings of one word, one typing mistake apart at most."""
    a, b = a.replace("-", "").replace("'", ""), b.replace("-", "").replace("'", "")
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


def plain(text: str) -> tuple[str, list[int]]:
    """The text with ordinary spaces, hyphens and accents, nothing invisible, and where each character came from."""
    kept, origins = [], []
    for match in re.finditer(r"(?s).[\u0300-\u036f]*", text):
        for rank, char in enumerate(unicodedata.normalize("NFC", match[0])):
            category = unicodedata.category(char)
            if category == "Cf":
                continue
            kept.append(" " if char != "\n" and char.isspace() else "-" if category == "Pd" else char)
            origins.append(match.start() + rank)
    return "".join(kept), [*origins, len(text)]


def looks_like_a_person(organisation: str) -> bool:
    """« Nom structure : Karim Benslimane », a sole trader or a mistake."""
    found = name_words(organisation)
    return 2 <= len(found) <= 3 and not any(word in words() for word in found)


def names_written_in_words(texts: list[str]) -> set[str]:
    """Runs of two to four words, glued as in « peintures-du-coeur.fr »; one is an ordinary word, or it may be a person."""
    found = set()
    for text in texts:
        all_words = re.findall(r"[^\W\d_]+", fold(p.EMAIL.sub("|", text)).replace("œ", "oe"))
        for size in (2, 3, 4):
            for rank in range(len(all_words) - size + 1):
                run = all_words[rank : rank + size]
                if any(len(word) > 3 and word in words() for word in run):
                    found.add("".join(run))
    return found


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
            fold(zone.text)
            for zone in zones
            if zone.kind == "field:Nom structure" and len(zone.text) > 4 and not looks_like_a_person(zone.text)
        }
        self.about_professional_account = any(p.PROFESSIONAL_ACCOUNT.search(zone.text) for zone in zones)
        if self.about_professional_account:
            self.requester_role = "professional"
        for zone in zones:
            self.organisations |= {fold(match[1]).strip(" *") for match in p.NEW_ORGANISATION.finditer(zone.text)}
        self.written_names = names_written_in_words([zone.text for zone in zones])
        self.requester_role = self.writer_role()
        self.organisation_places = [self.places_of_organisations(zone.text) for zone in zones]
        self.email_places = [[match.span() for match in p.EMAIL.finditer(zone.text)] for zone in zones]
        self.mentions_in: list[list[Mention]] = [[] for _ in zones]
        self.mentions: list[Mention] = []
        self.people: list[Person] = []
        self.addresses: list[Address] = []
        self.hits: list[list[Hit]] = [[] for _ in zones]
        self.professional_phones: set[str] = set()

    def writer_role(self) -> Optional[Role]:
        """The record's role, or what the requester says of themselves; None if nothing proves either."""
        written = [
            zone.text for zone in self.zones if zone.author == "requester" and zone.kind in ("subject", "message")
        ]
        if any(p.WRITER_SAYS_USER.search(text) for text in written):
            return "user"
        if self.requester_role:
            return self.requester_role
        if any(p.WRITER_IS_USER.search(text) for text in written):
            return "user"
        domain = self.requester.email.split("@")[-1]
        of_organisation = not p.OWN_DOMAIN.search(domain) and self.domain_role(domain) == "professional"
        if of_organisation or any(p.WRITER_IS_PROFESSIONAL.search(text) for text in written):
            return "professional"
        return None

    def domain_role(self, domain: str) -> Optional[Role]:
        """An address proves a role only at a mail provider or at a known kind of organisation."""
        if p.CONSUMER_DOMAIN.match(domain):
            return "user"
        requester_domain = self.requester.email.split("@")[-1].lower()
        own = self.requester_role == "professional" and domain.lower() == requester_domain
        name = re.sub(r"[^a-z]", "", fold(domain.rsplit(".", 1)[0]))
        of_requester = set(name_words(self.requester.name))
        named = (name in self.written_names and not any(word in name for word in of_requester if len(word) > 2)) or any(
            len(word) > 3 and word in name for organisation in self.organisations for word in name_words(organisation)
        )
        return "professional" if own or named or p.ORGANISATION_DOMAIN.search(domain) else None

    def mask(self) -> list[list[Span]]:
        for rank, zone in enumerate(self.zones):
            if zone.reads_names:
                for start, end, source in self.name_candidates(rank, zone.text):
                    self.add_mention(rank, start, end, source)
        for mention in list(self.mentions):
            if other := p.OTHER_NAME.match(self.zones[mention.zone].text[mention.end :]):
                self.add_mention(mention.zone, mention.end + other.start(1), mention.end + other.end(1), "other name")
        for mention in self.mentions:
            self.mentions_in[mention.zone].append(mention)
            self.weigh(mention)
            self.weigh_team(mention)
            self.weigh_signature(mention)
        self.hear_model()
        self.share_clues()
        self.group()
        self.share_roles()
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
                and (any(word not in words() for word in found) or value.isupper())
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
            rare = [w for w in found if w not in words() and w not in p.NOT_NAMES and not is_verb(w)]
            if rare and found[0] in rare:
                size = len(match[1]) if len(rare) == len(found) else len(match[1].split()[0])
                yield match.start(1), match.start(1) + size, "title"
        for match in p.FOREIGN_NAME.finditer(text):
            yield match.start(), match.end(), "first name"
        yield from self.names_near_birth(text)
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
                    shouted = len(found[0]) > 1 and text[start:end].isupper() and name.score < 0.9
                    if part[0][:1].islower() or shouted:
                        continue
                rare_word = len(found) == 1 and part[0][:1].islower()
                if rare_word and name.score < 0.8 and not p.BORN_AFTER.match(text[start + part.end() :]):
                    continue
                yield start + part.start(), start + part.end(), "model"

    def names_near_birth(self, text: str) -> Iterator[tuple[int, int, str]]:
        """Names given by a form on one line, or by « né le »: on two lines, or in lower case."""
        for match in p.INLINE_FORM_NAME.finditer(text):
            if len(match[1].split()) <= 4 and not re.search(r"\d|@", match[1]):
                yield match.start(1), match.end(1), "form"
        for match in p.NAME_ABOVE_FIRST_NAME.finditer(text):
            above, below = name_words(match[1]), name_words(match[2])
            if len(above) <= 2 and len(below) == 1 and below[0] not in words() and not set(above) & p.NOT_NAMES:
                yield match.start(1), match.end(1), "title"
                yield match.start(2), match.end(2), "first name"
        for match in p.LOWER_CASE_NAME_BORN.finditer(text):
            found = name_words(match[1])
            while found and (found[0] in p.NOT_NAMES or found[0] in words()):
                found = found[1:]
            if len(found) >= 2 and any(word not in words() for word in found):
                yield match.start(1) + match[1].rfind(match[1].split()[-len(found)]), match.end(1), "title"

    def add_mention(self, rank: int, start: int, end: int, source: str) -> None:
        text = self.zones[rank].text
        start, end = trim_name(text, start, end)
        if end - start < 2:
            return
        if particle := p.CAPITALISED_PARTICLE.search(text[max(0, start - 8) : start]):
            start -= len(particle[0])
        written = text[start:end]
        if any(a < end and start < b for a, b in self.email_places[rank]):
            return
        if re.search(r"[@/\d]|http", written):
            return
        found = name_words(written)
        if not found or (len(found) == 1 and (len(found[0]) < 2 or found[0] in p.NOT_NAMES)):
            return
        if any(p.ELIDED_WORD.fullmatch(word) for word in found) or self.is_file_name(text, start, end):
            return
        if source == "model" and self.is_plain_word(text, start, end, found):
            return
        explicit = p.EXPLICIT_USER_BEFORE.search(text[max(0, start - 70) : start])
        if (source != "title" and not (explicit and self.in_ticket_organisation(rank, start, end))) and (
            self.is_organisation(rank, start, end, found) or self.is_place_or_product(text, start, end, found)
        ):
            return
        for mention in self.mentions:
            if mention.zone == rank and mention.start < end and start < mention.end:
                if mention.source == "title" and source == "model" and mention.end >= end:
                    return
                mention.start, mention.end = min(start, mention.start), max(end, mention.end)
                mention.words = name_words(text[mention.start : mention.end])
                return
        self.mentions.append(Mention(rank, start, end, found, source))

    def is_file_name(self, text: str, start: int, end: int) -> bool:
        cut_short = re.match(r"\w\b", text[end:]) and p.FILE_EXTENSION.match(text[end - 3 :])
        return bool(p.FILE_EXTENSION.match(text[end:]) or cut_short or p.FILE_NAME_END.search(text[start:end]))

    def is_plain_word(self, text: str, start: int, end: int, found: tuple[str, ...]) -> bool:
        """What the model takes for a name but reads as a verb, « L'Équipage » or « Vita services »."""
        if len(found) == 1 and re.match(r"[lL]['’]\w", text[start:end]):
            return True
        if len(found) == 1 and text[start].islower():
            return is_verb(found[0]) and not p.BORN_AFTER.match(text[end:])
        return text[start].isupper() and any(
            word in words() and re.search(rf"\s{re.escape(word)}\b", text[start:end]) for word in found[1:]
        )

    def is_place_or_product(self, text: str, start: int, end: int, found: tuple[str, ...]) -> bool:
        before, after = text[max(0, start - 14) : start], text[end : end + 40]
        if p.POSTCODE_JUST_BEFORE.search(before[-8:]) or p.ARTICLE_JUST_BEFORE.search(before[-3:]):
            return True
        if p.LABEL_AFTER.match(after) or p.OUR_PRODUCT_AFTER.match(after[:20]) or p.PUBLIC_BODY.match(text[start:end]):
            return True
        if len(found) == 1:
            software = p.SOFTWARE_JUST_BEFORE.search(before) and text[start:end].isupper()
            return bool(p.BUSINESS_WORD_AFTER.match(after[:20]) or software)
        return False

    def closes_organisation(self, text: str, start: int) -> bool:
        """A name at the end of an organisation's own: « Centre Social Untel »."""
        line = text[max(0, start - 70) : start].split("\n")[-1]
        head = p.ORGANISATION_HEAD.search(line)
        return bool(
            text[start].isupper()
            and p.SEVERAL_WORDS_BEFORE.search(text[max(0, start - 60) : start].split("\n")[-1])
            and head
            and head[0][0].isupper()
            and all(word[0].isupper() or fold(word) in p.ORGANISATION_LINKS for word in head[0].split())
        )

    def is_organisation(self, rank: int, start: int, end: int, found: tuple[str, ...]) -> bool:
        text = self.zones[rank].text
        first = re.sub(r"^[lLdD]['’]", "", text[start:end].split()[0])
        return bool(
            p.ORGANISATION_WORD.search(text[max(0, start - 40) : start])
            or (len(found) > 1 and p.ORGANISATION_WORD.fullmatch(first + " "))
            or self.in_ticket_organisation(rank, start, end)
            or self.closes_organisation(text, start)
        )

    def places_of_organisations(self, text: str) -> list[tuple[int, int]]:
        folded = folded_in_place(text) if self.organisations else ""
        return [match.span() for name in self.organisations for match in re.finditer(re.escape(name), folded)]

    def in_ticket_organisation(self, rank: int, start: int, end: int) -> bool:
        return any(a <= start and end <= b for a, b in self.organisation_places[rank])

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

        mention.is_explicit = bool(p.EXPLICIT_USER_BEFORE.search(before) or p.EXPLICIT_USER_AFTER.search(after))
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
        if p.INSTITUTION_AFTER.search(after) and not p.TO_ASP.match(after):
            mention.professional += 2
        email = p.EMAIL.search(after[:60])
        domain_role = self.domain_role(p.AT.split(email[0])[-1]) if email else None
        if email and "\n\n" not in after[: email.start()]:
            if domain_role == "user":
                mention.user += 4
            elif domain_role == "professional" and not p.OWN_ADDRESS.search(email[0]):
                mention.professional += 3
        if p.SENDER_LINE.match(line) and p.WRITER_IS_USER.search(rest):
            mention.is_explicit = True
        elif p.MAIL_HEADER.match(line):
            mention.professional += 3 if domain_role == "professional" else 0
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

    def weigh_team(self, mention: Mention) -> None:
        """Clues that a person works with the writer, or holds an account on the site."""
        zone = self.zones[mention.zone]
        before = zone.text[max(0, mention.start - 70) : mention.start]
        after = zone.text[mention.end : mention.end + 70]
        titled = p.TITLE_JUST_BEFORE.search(before)
        by_requester = zone.author == "requester"
        clues = [bool(clue.search(before)) for clue in p.PROFESSIONAL_CLUES_BEFORE]
        # Why: an employer also calls « collaboratrice » an employee in insertion; an account says it is a colleague.
        clues.append(bool(p.TEAM_AFTER.search(after)) and ("collab" not in fold(after) or p.ACCOUNT_WORD.search(after)))
        clues.append(p.MEMBER_BEFORE.search(before) or p.MEMBER_AFTER.search(after))
        clues.append(p.SEVERAL_TITLED.search(before) and not by_requester)
        clues.append(p.JOB_GLUED_AFTER.match(after) and not titled)
        clues.append(p.RECEIVED_AFTER.match(after))
        clues.append(p.FORWARDED_AFTER.match(after) and not by_requester)
        clues.append(p.SITE_USER_BEFORE.search(before) and self.requester_role != "user")
        mention.professional += 3 * sum(map(bool, clues))
        if p.SUPPORT_AFTER.match(after) and not titled:
            mention.professional += 6
        if zone.author in ("note", "support") and not titled and p.COLLEAGUE_GREETING.search(before):
            mention.professional += 4

    def weigh_signature(self, mention: Mention) -> None:
        """A name alone on its line after a closing formula, title included, is the writer's."""
        zone = self.zones[mention.zone]
        text = zone.text
        if p.FIRST_NAME_BELOW.match(text[mention.end : mention.end + 60]):
            mention.user += 4
        if zone.author != "requester":
            return
        before = text[max(0, mention.start - 70) : mention.start]
        line_start = text.rfind("\n", 0, mention.start) + 1
        line_end = text.find("\n", mention.end)
        rest = text[mention.end :].strip()
        line_before = text[:line_start].rstrip().rsplit("\n", 1)[-1]
        opens_line = p.TITLE_ALONE.fullmatch(text[line_start : mention.start])
        closes_line = not text[mention.end : line_end if line_end >= 0 else len(text)].strip(" .,")
        titled = p.TITLE_JUST_BEFORE.search(before)
        if self.requester_role == "user":
            signed = zone.kind == "message" and len(rest) < 260 and opens_line
            closing = p.CLOSING.search(line_before) or not rest.strip(" .") or p.THANKS_OR_YOURS.search(line_before)
            if p.SELF_BEFORE.search(before) or (signed and closing):
                mention.user += 7
                mention.is_self = True
        elif titled and opens_line and closes_line:
            if p.CLOSING_LINE.match(line_before.strip()) and p.SIGNATURE_DETAIL.search(rest[:200]):
                mention.professional += 3
            closing = p.CLOSING.search(line_before) or p.THANKS_AHEAD.search(line_before)
            if self.requester_role == "professional" and len(rest) < 260 and closing:
                mention.professional += 3

    def hear_model(self) -> None:
        """The model's own opinion on each person's role is one clue among others."""
        for mention in self.mentions:
            for name in self.names[mention.zone] if self.names else []:
                heard = name.start < mention.end and mention.start < name.end
                if heard and max(name.user, name.professional) > 0.8:
                    # Why: letting a user through is worse than hiding a professional, so « user » weighs more.
                    if name.user > name.professional:
                        mention.user += 2
                    elif mention.professional or (self.requester_role and name.professional > 0.95):
                        mention.professional += 1
                    break

    def neighbours(self) -> list[tuple[Mention, Mention]]:
        ordered = sorted(self.mentions, key=lambda mention: (mention.zone, mention.start))
        return [(one, two) for one, two in zip(ordered, ordered[1:]) if one.zone == two.zone]

    def share_clues(self) -> None:
        """In « X et Y » or in a list, a name without any clue takes its neighbour's."""
        pairs = self.neighbours()
        for known, unknown in (*pairs, *((two, one) for one, two in reversed(pairs))):
            if unknown.professional or unknown.user or not (known.professional or known.user):
                continue
            if self.is_joined(*sorted((known, unknown), key=lambda mention: mention.start)):
                unknown.professional, unknown.user = min(known.professional, 3), min(known.user, 3)

    def is_joined(self, one: Mention, two: Mention) -> bool:
        text = self.zones[one.zone].text
        between = text[one.end : two.start]
        listed = (
            p.NEXT_LINE.fullmatch(between)
            and re.match(r"[ .\t]*(?:\n|$)", text[two.end :])
            and re.search(r"(?:^|\n)[ \t•\-]*$", text[: one.start])
        )
        return bool(listed or p.COORDINATED.fullmatch(between)) and (len(one.words) > 1) == (len(two.words) > 1)

    def share_roles(self) -> None:
        """Once people are known, one without a role takes that of the person listed beside them."""
        for pair in self.neighbours():
            text = self.zones[pair[0].zone].text
            if (
                not p.LISTED.fullmatch(text[pair[0].end : pair[1].start])
                or (len(pair[0].words) > 1) != (len(pair[1].words) > 1)
                or p.GREETING_NEAR.search(text[: pair[0].start][-30:])
            ):
                continue
            for known, unknown in (pair, pair[::-1]):
                if unknown.person is known.person or unknown.person.professional != unknown.person.user:
                    continue
                if known.person.professional > known.person.user:
                    unknown.person.professional += 2
                elif known.person.user > known.person.professional:
                    unknown.person.user += 2

    def add_weight(self, target: Mention | Person, weight: float) -> None:
        """Counts for the requester's own role."""
        if self.requester_role == "user":
            target.user += weight
        elif self.requester_role == "professional":
            target.professional += weight

    def is_signature(
        self, mention: Mention, text: str, line_start: int, alone: bool, titled: Optional[re.Match], rest: str
    ) -> bool:
        if text.strip(" .!\n") == text[mention.start : mention.end].strip(" ."):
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
        if (
            p.NAME_LABEL_BETWEEN.fullmatch(between)
            and between.count("\n") <= 2
            and len(one.words) + len(two.words) <= 6
        ):
            return True
        after = zone.text[one.end :]
        if p.OTHER_NAME.match(after) and two.start - one.end < 70 and p.OTHER_NAME_JUST_BEFORE.search(between):
            return True
        if one.source == two.source == "table" and "|" in between and "\n" not in between:
            return True
        return bool(
            len(one.words) == len(two.words) == 1
            and re.fullmatch(r"\s*\(\s*|\s*\n\s*", between)
            # Why: « DURAND⏎Awa » is one person, « Awa⏎Moussa » are two.
            and ("(" in between or zone.text[one.start : one.end].isupper() != zone.text[two.start : two.end].isupper())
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
        first = self.people[0]
        if first is not person and first.user >= 12 and any(mention.is_self for mention in block):
            first.words |= person.words
            first.mentions += person.mentions
            first.user += person.user
            first.professional += person.professional
            for mention in person.mentions:
                mention.person = first
            self.people = [other for other in self.people if other is not person]
            person = first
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
                domain_role = self.domain_role(domain)
                public = domain_role == "user"
                role: Optional[Role]
                if address == own and self.requester_role:
                    known = self.people and max(self.people[0].professional, self.people[0].user) >= 12
                    self.addresses.append(
                        Address(
                            rank, match.start(), match.end(), self.requester_role, self.people[0] if known else None
                        )
                    )
                    continue
                person = self.written_before(rank, match.start()) or self.named_in(
                    re.sub(r"[.\-_]", "", fold(local)), public
                )
                if person and public:
                    person.user += 2
                elif person and domain_role:
                    person.professional += 2
                of_organisation = self.about_professional_account or (
                    self.requester_role != "user"
                    and zone.author == "requester"
                    and p.SIRET_NEAR_AFTER.match(zone.text[match.end() :])
                )
                shared = domain_role or p.SHARED_MAILBOX.match(local)
                role = None if person else "professional" if of_organisation or (shared and not public) else "user"
                if zone.kind == "field:Email et/ou ID candidat" and (role != "professional" or match[0].lower() != own):
                    role = "user"
                    person = person if person and person.is_user else None
                self.addresses.append(Address(rank, match.start(), match.end(), role, person))

    def written_before(self, rank: int, position: int) -> Optional[Person]:
        """In « Prénom Nom <adresse> », the address is that person's."""
        text = self.zones[rank].text
        return next(
            (m.person for m in self.mentions_in[rank] if p.MAIL_BRACKET.fullmatch(text[m.end : position])),
            None,
        )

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
        return [m for m in self.mentions_in[rank] if m.end <= position and position - m.end < distance]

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
            before = text[max(0, number.start - 200) : number.start]
            if number.kind == "date de naissance" and (
                not is_birth_date(text, number) or p.STREET_JUST_BEFORE.search(before[-25:])
            ):
                continue
            if number.kind in ("identifiant", "n° de PASS") and p.FOREIGN_LINK.search(before):
                continue
            if number.kind != "téléphone" and "://" in before[-120:] and p.ORGANISATION_LINK.search(before[-120:]):
                continue
            take(number.start, number.end, number.kind)
        for match in p.USER_ID_AFTER_WORD.finditer(text):
            take(match.start(1), match.end(1), "identifiant")
        for match in p.ODD_BIRTH_DATE.finditer(text):
            take(match.start(1), match.end(1), "date de naissance")
        for match in p.ADMIN_USER_ID.finditer(text):
            take(match.start(1), match.end(1), "identifiant")
        for match in p.ADDRESS_ANSWER.finditer(text):
            of_organisation = p.ORGANISATION_ADDRESS.search(text[max(0, match.start() - 60) : match.start(1)])
            if re.search(r"\d", match[1]) and p.ADDRESS_WORD.search(match[1]) and not of_organisation:
                take(match.start(1), match.end(1), "adresse")
        for match in (*p.POSTAL_ADDRESS_LINE.finditer(text), *p.LIVES_AT.finditer(text)):
            take(match.start(1), match.end(1), "adresse")
        for match in p.ADDRESS.finditer(text):
            if self.is_home(rank, match):
                take(match.start(), match.end(), "adresse")
        self.hits[rank] += [Hit(start, end, kind, self.closest_user(rank, start)) for start, end, kind in taken]

    def is_home(self, rank: int, match: re.Match) -> bool:
        zone = self.zones[rank]
        number = match.start() + re.search(r"\d", match[0]).start()
        around = zone.text[max(0, number - 70) : number]
        if p.OFFICE_CLUE.search(around[-45:]) or self.in_signature(rank, number):
            return False
        if p.HOME_CLUE.search(around):
            return True
        person = self.last_person(rank, number, 220)
        of_user = person.is_user if person else self.requester_role == "user" and zone.author == "requester"
        return of_user and bool(re.search(r"\d{5}", match[0]))

    def in_signature(self, rank: int, position: int) -> bool:
        """Whether this place is in a professional's signature: a closing formula, then no user named."""
        zone = self.zones[rank]
        if zone.author not in ("requester", "note") or self.requester_role == "user":
            return False
        closings = [match.end() for match in p.SIGNATURE_START.finditer(zone.text[:position])]
        if not closings or position - closings[-1] > 500:
            return False
        named = [m for m in self.mentions_in[rank] if closings[-1] - 2 <= m.start and m.end <= position]
        return bool(named) and not any(mention.person.is_user for mention in named)

    def is_professional_phone(self, rank: int, match: re.Match) -> bool:
        zone = self.zones[rank]
        number = re.sub(r"\D", "", match[0])[-9:]
        if number in self.professional_phones:
            return True
        if zone.kind.startswith("field:Num"):
            if self.requester_role == "professional":
                self.professional_phones.add(number)
            return self.requester_role == "professional"
        if p.PHONE_OF_USER_AFTER.match(zone.text[match.end() : match.end() + 60]):
            return False
        before = zone.text[max(0, match.start() - 160) : match.start()]
        if self.is_phone_of_professional(rank, match.start(), before):
            self.professional_phones.add(number)
            return True
        if p.SWITCHBOARD_CLUE.search(before[-45:]):
            return True
        if p.USER_PHONE_CLUE.search(before[-45:]):
            return False
        by_professional = self.requester_role == "professional"
        if by_professional and zone.author == "requester" and p.OWN_PHONE_CLUE.search(before[-45:]):
            return True
        asked_for = p.REQUEST_FORM_PHONE.search(before) and by_professional
        if self.in_signature(rank, match.start()) or asked_for:
            self.professional_phones.add(number)
            return True
        in_form = p.PHONE_LABEL.search(before) and p.PERSONAL_FORM.search(
            zone.text[max(0, match.start() - 500) : match.start()]
        )
        person = self.last_person(rank, match.start(), 600 if in_form else 160)
        if person:
            if not person.is_user:
                self.professional_phones.add(number)
            return not person.is_user
        return (
            by_professional
            and len(zone.text) - match.end() < 80
            and not re.search(r"\b(?:il|elle|lui)\b", before[-60:])
        )

    def is_phone_of_professional(self, rank: int, position: int, before: str) -> bool:
        """« Mon numéro est le… », or « elle est joignable au… » said of a colleague."""
        if self.requester_role == "professional" and self.zones[rank].author == "requester":
            if p.HOW_TO_REACH_ME.search(before):
                return True
        person = self.last_person(rank, position, 400) if p.REACHABLE.search(before) else None
        return bool(person and not person.is_user)

    def closest_user(self, rank: int, position: int) -> Optional[Person]:
        """The user named closest before in the zone, else after; failing that, the ticket's only user."""
        here = [m for m in self.mentions_in[rank] if m.person.is_user]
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
            if zone.kind == "field:Nom structure" and not looks_like_a_person(zone.text):
                continue
            covered = self.covered(rank)
            in_file_name = zone.kind == "attachment"
            word_pattern = r"[^\W\d_]+" if in_file_name else r"[^\W\d_]+(?:['’\-][^\W\d_]+)*"
            for match in re.finditer(word_pattern, zone.text):
                if all(covered[match.start() : match.end()]):
                    continue
                word = fold(match[0])
                person = (
                    user_words.get(word)
                    or self.glued_user(word, user_words)
                    or self.misspelt_user(match[0], word, user_words, professional_words)
                )
                if not person:
                    continue
                if not in_file_name and (word in professional_words or not self.is_name_here(rank, match, word)):
                    continue
                start = match.start() - self.particle_size(zone.text, match, word, person, in_file_name)
                self.hits[rank].append(Hit(start, match.end(), "nom", person))

    def glued_user(self, word: str, user_words: dict[str, Person]) -> Optional[Person]:
        """« PrénomNOM » written in one word."""
        if len(word) < 7 or word in words():
            return None
        for known, person in user_words.items():
            if word.startswith(known) and len(known) >= 3:
                rest = word[len(known) :]
                written = {
                    re.sub(r"[ '\-]", "", fold(self.zones[m.zone].text[m.start : m.end])) for m in person.mentions
                }
                if rest in person.words | written:
                    return person
        return None

    def misspelt_user(
        self, written: str, word: str, user_words: dict[str, Person], professional_words: set[str]
    ) -> Optional[Person]:
        if len(word) < 6 or not written[0].isupper():
            return None
        if word in words() or word in professional_words:
            return None
        return next(
            (person for known, person in user_words.items() if len(known) >= 6 and is_same_word(word, known)), None
        )

    def covered(self, rank: int) -> bytearray:
        """One byte per character: 1 where a name, an address or a number already stands."""
        marks = bytearray(len(self.zones[rank].text))
        for place in (*self.hits[rank], *self.mentions_in[rank], *(a for a in self.addresses if a.zone == rank)):
            marks[place.start : place.end] = b"\1" * (place.end - place.start)
        return marks

    def is_name_here(self, rank: int, match: re.Match, word: str) -> bool:
        """A user's name that is also a word counts only where it is written as a name."""
        text, start = self.zones[rank].text, match.start()
        if word in words():
            if not match[0][0].isupper():
                return False
            sentence_start = re.search(r"(?:^|[.!?\n:]\s*)$", text[:start][-4:])
            if sentence_start and not match[0].isupper():
                return False
        if p.ORGANISATION_WORD.search(text[max(0, start - 40) : start]):
            return False
        return not self.in_ticket_organisation(rank, start, match.end())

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
        for zone, hits in zip(self.zones, self.hits):
            merged: list[Hit] = []
            for hit in sorted(hits, key=lambda hit: (hit.start, -hit.end)):
                if merged and hit.start < merged[-1].end:
                    merged[-1] = merged[-1]._replace(end=max(hit.end, merged[-1].end))
                elif (
                    merged
                    and hit[2:] == merged[-1][2:] == ("nom", hit.person)
                    and zone.text[merged[-1].end : hit.start] == " "
                ):
                    merged[-1] = merged[-1]._replace(end=hit.end)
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
    texts = [plain(zone.text) for zone in zones]
    cleaned = [Zone(zone.kind, zone.author, text) for zone, (text, _) in zip(zones, texts)]
    if names:
        names = [
            [n._replace(start=bisect_left(origins, n.start), end=bisect_left(origins, n.end)) for n in found]
            for found, (_, origins) in zip(names, texts)
        ]
    spans = Ticket(cleaned, requester, names, staff).mask()
    return [
        # Why: an accent written apart, or an invisible sign, goes with the letter before it.
        [span._replace(start=origins[span.start], end=origins[span.end]) for span in found]
        for found, (_, origins) in zip(spans, texts)
    ]


def apply(text: str, spans: list[Span]) -> str:
    for start, end, label in reversed(spans):
        text = text[:start] + label + text[end:]
    return text
