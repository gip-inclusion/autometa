"""Invents annotated support tickets to train the masking model: every person, place and sentence here is made up."""

import json
import random
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

# A hundred tickets written one by one; the ones below multiply shapes these are too few to teach.
WRITTEN = Path(__file__).parent.parent / "tests" / "fixtures" / "masking_tickets.json"

FIRST_NAMES = (
    "Lucien Margaux Ferdinand Odette Bintou Mamadou Nadir Safia Yohan Capucine Anselme Rokhaya Tomasz Oksana Rachida "
    "Hippolyte Solveig Ibrahima Zineb Gaspard Clothilde Bakari Leïla Armand Josette Kévin Priscilla Moussa Farah "
    "Édouard Garance Sekou Naïma Loïc Perrine Selim Thérèse Boris Awa Mehdi Colette Yassine Eulalie Amadou Salomé Karim "
    "Bérengère Dragan Fanta Joris Hawa Gwenaël Mireille Rayan Ondine Souleymane Tiphaine Walid Noémie Zoran"
).split()
# Family names are built from syllables, so that none is anyone's on purpose.
FRENCH = (
    "Bra Cor Dul Fer Gar Lan Mor Per Qui Ros Tal Ver Bel Cha Des Gui Mar Pel Sau Tri Bou Ker Lou Nor Pon".split(),
    "bou cha dan gou len man nau que ran sel tau vil zin mor pin rol".split(),
    "ard eau el ier in ois on ot oux ville ac an et iac".split(),
)
FOREIGN = (
    "Ama Dja Kha Zou Tra Dia Oua Nga Mbe Sidi Hama Ter Kov Rad Pet Tei Van".split(),
    "bi mou ra ki dé ma lou no vi pu sso".split(),
    "ré ni ko la wi ski dja ne ti ka ri".split(),
)
ORGANISATIONS = [
    "Régie des Trois Ponts",
    "Les Ateliers du Bocage",
    "Chantier Terre et Lien",
    "Recyclerie La Grande Ourse",
    "Association Tremplin Sud",
    "Atout Propre Services",
    "Mission locale du Val Perdu",
    "Entraide et Travail",
    "Halte Verte",
    "Pont Neuf Insertion",
    "CCAS de Vallorne",
    "Cap Emploi 99",
    "ETTI Horizon",
    "Les Jardins de Mirelle",
]
TOWNS = ["Vallorne", "Montclair-sur-Oise", "SAINT-ORENS LE VIEUX", "Boisrenard", "Portelune", "VILLEBRUME", "Aubrières"]
STREETS = [
    "rue des Tanneurs",
    "avenue du Moulin Neuf",
    "chemin des Écluses",
    "rue du 11 novembre 1918",
    "Rue Marcel PAGNOL",
    "boulevard Voltaire",
    "Grande Rue",
]
SUPPORT_TEAM = ["Basile", "Ombeline", "Gaétan", "Maëlys", "Timothée", "Aliénor", "Isidore"]
JOBS = [
    "Conseillère en insertion professionnelle",
    "Directeur",
    "Assistante sociale",
    "Chargée de recrutement",
    "Responsable RH",
    "Encadrante technique",
    "CIP",
]
MONTHS = "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split()

# <U1:…> is a user, <P1:…> a professional; the word after the colon says how the person is written, or which data.
PHRASES = {
    "hello": ["Bonjour,\n", "Bonjour\n", "Bonjour Madame,\n", "", "bonjour,\n", "Bonjour <team>,\n"],
    "title": ["M. ", "Mr ", "Mme ", "Monsieur ", "Madame ", "M ", "MR ", "Mme "],
    "signature": [
        "Cordialement,\n<P1:signed>",
        "Bien cordialement\n\n<P1:signed>\n<job>\n<organisation>\n<office>\n<P1:phone>\n<P1:email>",
        "Merci d'avance,\nMme <P1:last>",
        "Merci par avance\n<P1:signed> <job>",
        "Cdt,\n<P1:signed> - <job>",
        "Je vous remercie.\n Bien à vous,\n<P1:signed>\n<job>\n<P1:phone>\n<office>",
        "Cordialement, <P1:signed> <job> <organisation> <office> Tél : <P1:phone>",
    ],
    "support": [
        "Bonne journée,\n<team>\nSupport technique des emplois de l'inclusion\nSuivez nos webinaires",
        "Bonne journée, <team> Support technique des emplois de l'inclusion Suivez nos webinaires",
    ],
}
# Type of the requester, subject, then who writes and what.
SHAPES = [
    (
        "professional",
        "Prolongation",
        [
            (
                "requester",
                "<hello>Le PASS IAE de <title><U1:full>, embauché chez nous (<organisation>), s'est arrêté le <recent>. "
                "Monsieur vient de loin et manque de transport. Une rallonge est-elle possible ?\n<signature>",
            ),
            ("note", "Hello <team>, encore la même question que ce matin"),
            (
                "support",
                "Bonjour Madame <P1:last>,\nLe PASS de <title><U1:full> (n° <U1:pass>) ne se rallonge plus : "
                "il est fini depuis le <recent>.\n<support>",
            ),
        ],
    ),
    (
        "professional",
        "Une collègue coincée dehors",
        [
            (
                "requester",
                "<hello><P2:signed>, qui entrait encore la veille, tombe sur un écran vide.\nQue faire ?\n<signature>",
            )
        ],
    ),
    (
        "professional",
        "Connexion",
        [
            (
                "requester",
                "<hello>ma collaboratrice <P2:signed> n'a plus son accès et la deuxième tentative échoue aussi.\n"
                " Elle est joignable au <P2:phone> ou <P2:email>.\n<signature>",
            )
        ],
    ),
    (
        "professional",
        "Deux établissements",
        [
            (
                "requester",
                "<hello>il manque un accès à deux collaborateurs (<P2:signed> et <P3:signed>), une autre personne "
                "les rejoint lundi.\n<signature>",
            ),
            (
                "support",
                "Bonjour Madame <P1:last>,\n1. Ajouter Mme <P2:last>, Mme <P3:last> puis la personne de lundi\n"
                "Envoyez-nous le courriel de Mme <P2:last> et celui de Mme <P3:last>.\n<support>",
            ),
            (
                "requester",
                "Bonjour,\nMes collègues à ajouter,\n les voici :\n<P2:signed>\n<P3:signed>\n<P4:signed>.\n"
                "Ils suivent des allocataires du RSA.\n<signature>",
            ),
        ],
    ),
    (
        "professional",
        "Fiches salariés",
        [
            (
                "requester",
                "<title><U1:last> et <title><U2:last> n'apparaissent pas côté ASP, la paie est bloquée.\n<signature>",
            ),
            ("note", "Pour <U1:full> - <U1:pass>\nFS intégrée\nPour <U2:full> - <U2:pass>\nFS intégrée"),
        ],
    ),
    (
        "professional",
        "allocataire",
        [
            (
                "requester",
                "<hello>la personne en question est l'allocataire <U1:full> née le <U1:birth> (ex <U1:maiden>)\n"
                " Cordialement\n <P1:signed>\n <P1:phone>\n Bureau fermé le vendredi",
            )
        ],
    ),
    (
        "professional",
        "Fiche ASP",
        [
            (
                "requester",
                "<hello>Par où passer pour envoyer <title><U1:last> à l'ASP ? Rien ne part ce mois-ci.\n"
                "Cordialement,\n<P1:signed>.",
            )
        ],
    ),
    (
        "professional",
        "Compte en double",
        [
            (
                "requester",
                "Bonjour,\n Le site refuse la création : l'usager aurait un compte, avec l’identifiant <U1:id>.\n"
                " Il ne se rappelle aucune adresse.",
            ),
            ("support", "Bonjour,\nComment s'appelle cette personne, et quand est-elle née ?\n<support>"),
            ("requester", "Réponse ci-dessous :\n <U1:LAST>\n <U1:first> Né le <U1:birth> <U1:email>\n Bien à vous."),
        ],
    ),
    (
        "candidat",
        "Adresse mail",
        [
            ("requester", "je n'ouvre plus mon ancienne boite, écrivez moi à <U1:email>"),
            ("support", "Bonjour,\nDonnez-nous votre nom et votre date de naissance.\n<support>"),
            ("requester", "<U1:full> <U1:birth>"),
        ],
    ),
    (
        "candidat",
        "doublon",
        [
            ("requester", "Bonsoir et merci.\nJe suis MR <U1:full>, naissance à <town> Le <U1:birth>\nBien à vous."),
            ("requester", "Bonjour,\ntoujours aucune nouvelle ici.\nBien à vous,\nMR <U1:full>."),
        ],
    ),
    (
        "candidat",
        "Soucis connexion",
        [("requester", "Bonjour c'est <U1:lower> nee le <U1:birth> a <town>\nEnvoyé du portable")],
    ),
    (
        "candidat",
        "connexion",
        [("requester", "<U1:lower> née le <U1:birth>  j'habite <U1:address> mon tel c est <U1:phone>")],
    ),
    (
        None,
        "Demande de suspension du PASS IAE pour <U1:glued>",
        [
            (
                "requester",
                "Une suspension de PASS IAE est demandée : Prénom du candidat : <U1:first> Nom du candidat : <U1:LAST> "
                "Date de naissance du candidat <U1:birth> PASS IAE <U1:pass> Nom de votre organisation - Code de votre "
                "agence : 99553 Votre adresse e-mail <P1:email>",
            )
        ],
    ),
    (
        None,
        "Une organisation à vérifier",
        [
            (
                "requester",
                "Une organisation vient d'être créée et son habilitation reste à vérifier.\n Organisation :\n"
                " Nom : <ORGANISATION>\n ID : 11<digits>\n Type sélectionné par l’utilisateur : Autre",
            ),
            ("note", "non, pièce attendue"),
        ],
    ),
    (
        None,
        "Rattachement de votre compte utilisateur",
        [
            (
                "requester",
                "Un compte utilisateur est à rattacher à une organisation\nEmail actuel de l'utilisateur : <P1:email>\n"
                " Ancien email de l'utilisateur <P1:private>\n Profil utilisateur Employeur\n Détail du problème "
                "La page de connexion tourne en rond.\nCordialement.\n<P1:signed>\n Organisation 1 : <organisation>",
            )
        ],
    ),
    (
        None,
        "Contrôle",
        [
            (
                "requester",
                "Bonjour,\n Impossible de valider la campagne de <organisation>.\n Cordialement\n Madame <P1:signed>\n"
                " Service de l'emploi solidaire\n Mail :\n<P1:email>\n Tel : <P1:phone> ou <P1:phone>\n Bureau :\nC12\n<office>",
            )
        ],
    ),
    (
        "professional",
        "Changement adresse mail",
        [
            ("requester", "<hello><title><U1:last> utilise maintenant une autre adresse : <U1:email>.\n<signature>"),
            (
                "support",
                "Bonjour <P1:first>,\nIl nous manque la date de naissance de\nM. <U1:full>\npour la modifier.\n<support>",
            ),
        ],
    ),
    (
        "professional",
        "Erreur inscription candidat",
        [
            (
                "requester",
                "<hello>L'inscription de <title><U1:full>, email <U1:email>, tourne sans fin.\nMerci par avance\n<P1:signed>",
            ),
            (
                "requester",
                "Voici sa fiche : Nom : <U1:LAST>\n- Prénom : <U1:first>\n- adresse e-mail personnelle : <U1:email>\n"
                "- date de naissance : <U1:birth>\n- n° identifiant France Travail : 1<digits><digits><digits>9\n"
                "- adresse postale : <U1:address>\n- téléphone : <U1:phone>\nCordialement,",
            ),
        ],
    ),
    (
        "professional",
        "candidats",
        [
            (
                "requester",
                "<hello>Deux autres dans le même cas :\n <U1:full>: <U1:email> / N° PASS : <U1:pass>\n"
                " <U2:full> : <U2:email> / N° PASS : <U2:pass>\n<signature>",
            )
        ],
    ),
    (
        "professional",
        "",
        [
            (
                "support",
                "Bonjour Madame <P1:last>,\nM. <U1:last> est inscrit\ndeux fois\nsur le site.\nBonne journée,\n<team>\n"
                "Support technique des emplois de l'inclusion",
            ),
            (
                "requester",
                "Bonjour, gardez celle-ci pour Mr <U1:full>\n<U1:email>\nCordialement,\n<P1:signed>\n<job>\n"
                "<P1:phone> |\n<P1:email>\n<office>",
            ),
        ],
    ),
    (
        "professional",
        "éligibilité",
        [
            (
                "requester",
                "<hello>Mme <U1:last> commence lundi. <P2:signed> l'a reçue en entretien et la recommande.\n<P1:signed>",
            )
        ],
    ),
    (
        "professional",
        "Modification fiche",
        [
            (
                "requester",
                "Bonjour,\nUne lettre est fausse dans le prénom de Mme <U1:last>, affichée <U1:full>.\n"
                "Merci d'avance,\nMme <P1:last>",
            )
        ],
    ),
    (
        "professional",
        "administrateur",
        [
            (
                "requester",
                "<hello>Le mot de passe de notre administrateur est perdu (<P2:signed> <P2:private>)  ; nommez plutôt "
                "<P3:signed> <P3:email>\n<P1:signed>",
            )
        ],
    ),
    (
        "professional",
        "période d'essai",
        [
            (
                "requester",
                "<hello><title><U1:last> a quitté <organisation> au bout de deux jours. Monsieur préférait autre chose, "
                "Madame confirmera.\n<signature>",
            ),
            ("support", "Bonjour, Nous modifions la fiche. Monsieur devait nous appeler. <support>"),
        ],
    ),
    (
        None,
        "TR: dossier",
        [
            (
                "requester",
                "Bonjour,\nCeci vous concerne je crois,\n<P1:signed>\n---------- Message d'origine ----------\n"
                'De : <P2:signed> <<P2:email>>\nÀ : "<P1:email>" <<P1:email>>\nCC : <P3:signed> <<P3:email>>\n'
                "Sujet : Blocage\nBonjour Madame <P1:last>,\nMme <P3:last> m'a transmis vos questions. "
                "Le PASS de <U1:full> ne fonctionne pas.\nBien à vous,\n<P2:signed>\nÉducatrice spécialisée\n"
                "<organisation>\n<office>\n<P2:phone>",
            )
        ],
    ),
    (
        None,
        "Formulaire",
        [
            (
                "requester",
                "Nom : <U1:last>\nPrénom : <U1:first>\nCourriel : <U1:email>\n\n<hello>mon compte est fermé et je ne peux "
                "plus postuler. Mon téléphone est cassé.\n<U1:first>",
            ),
            ("support", "Bonjour <title><U1:last>,\nNous avons bien lu votre demande.\n<support>"),
            ("requester", "merci\n<U1:full>"),
        ],
    ),
    (
        None,
        "compte bloqué",
        [
            (
                "requester",
                "<hello>je veux travailler mais le site ne connaît pas <U1:email>, un coup de main svp\n<U1:signed>",
            ),
            ("support", "Bonjour <title><U1:last>,\nVotre compte est de nouveau ouvert.\n<support>"),
        ],
    ),
    (
        None,
        "2FA",
        [
            (
                "requester",
                "Bonjour le support, L’utilisateur <P1:initial> (35<digits>) (ou une personne qui se fait passer pour lui) "
                "demande une nouvelle double authentification.",
            )
        ],
    ),
]


def plain_letters(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFD", text) if not unicodedata.combining(char))


def in_address(text: str) -> str:
    return re.sub(r"[^a-z]", "", plain_letters(text).lower())


def last_name(rng: random.Random) -> str:
    if rng.random() < 0.35:
        particle = rng.choice(["Ben ", "El ", "Aït ", ""]) if rng.random() < 0.4 else ""
        end = rng.choice(FOREIGN[2]) if rng.random() < 0.6 else ""
        return particle + rng.choice(FOREIGN[0]) + rng.choice(FOREIGN[1]) + end
    name = rng.choice(FRENCH[0]) + (rng.choice(FRENCH[1]) if rng.random() < 0.6 else "") + rng.choice(FRENCH[2])
    if rng.random() < 0.08:
        return f"{name}-{rng.choice(FRENCH[0])}{rng.choice(FRENCH[2])}"
    return rng.choice(["Le ", "De "]) + name if rng.random() < 0.06 else name


def phone(rng: random.Random) -> str:
    """In the range kept for fiction."""
    written = rng.choice([
        "06 39 98 {} {}",
        "0639 98{}{}",
        "06.39.98.{}.{}",
        "+33 6 39 98 {} {}",
        "+33 (0)6 39 98 {} {}",
    ])
    return written.format(rng.randint(10, 99), rng.randint(10, 99))


def date(rng: random.Random, first: int, last: int) -> str:
    day, month, year = rng.randint(1, 28), rng.randint(1, 12), rng.randint(first, last)
    numbers = f"{day:02}/{month:02}/{year}"
    return rng.choice([
        numbers,
        numbers,
        numbers.replace("/", "."),
        numbers.replace("/", "-"),
        f"{day} {MONTHS[month - 1]} {year}",
        f"{day:02}’{month:02}.{year}",
    ])


def address(rng: random.Random, highest: int, before_postcode: str) -> tuple[str, str, str]:
    """Its number, its street and the rest."""
    return (
        str(rng.randint(1, highest)),
        rng.choice(STREETS),
        f"{before_postcode}{rng.randint(10000, 95999)} {rng.choice(TOWNS)}",
    )


@dataclass
class Person:
    key: str
    first: str
    last: str
    maiden: str
    provider: str
    organisation: str

    @property
    def is_user(self) -> bool:
        return self.key[0] == "U"

    def email(self, rng: random.Random, private: bool) -> str:
        first, last = in_address(self.first), in_address(self.last)
        local = rng.choice([f"{first}.{last}", f"{first[0]}{last}", f"{last}{first}{rng.randint(1, 99)}"])
        if private and rng.random() < 0.25:
            local = f"{rng.choice(FRENCH[0]).lower()}{rng.choice(FRENCH[1])}{rng.randint(10, 999)}"
        return f"{local}@{self.provider if private else self.organisation}"

    def name(self, rng: random.Random, form: str) -> str:
        first, last = self.first, self.last
        shouted = last.upper()
        forms = {
            "full": [f"{first} {shouted}", f"{shouted} {first}", f"{first} {last}", f"{last} {first}"]
            + [f"{shouted} {plain_letters(first).upper()}"],
            "signed": [f"{first} {shouted}", f"{first} {last}", f"{shouted} {first}"],
            "last": [last, shouted, shouted],
            "LAST": [shouted],
            "first": [first],
            "maiden": [self.maiden.upper()],
            "lower": [plain_letters(f"{last} {first}").lower(), plain_letters(f"{first} {last}").lower()],
            "glued": [plain_letters(first) + plain_letters(last).replace(" ", "").upper()],
            "initial": [f"{first} {last[0]}."],
        }
        return rng.choice(forms[form])

    def write(self, rng: random.Random, form: str) -> tuple[str, str]:
        """The text and its kind, as the fixture names them."""
        if form in ("email", "private"):
            return self.email(rng, self.is_user or form == "private"), "courriel"
        if form == "phone":
            return phone(rng), "telephone"
        if form == "birth":
            return date(rng, 1960, 2006), "naissance"
        if form == "id":
            return str(rng.randint(100000, 1999999)), "id_interne"
        if form == "address":
            return " ".join(address(rng, 150, "")), "adresse"
        if form == "pass":
            # Why: 99 stands where a real number has its year.
            number = f"9999999{rng.randint(10000, 99999)}"
            return rng.choice([number, number, f"{number[:5]} {number[5:7]} {number[7:]}"]), "pass"
        return self.name(rng, form), "nom"


def someone(rng: random.Random, key: str) -> Person:
    provider = rng.choice(["messagerie.example", "courriel.example"])
    organisation = rng.choice(["regie", "ateliers", "ml-val", "asso-lien", "insertion99"])
    return Person(key, rng.choice(FIRST_NAMES), last_name(rng), last_name(rng), provider, f"{organisation}.example")


def write(shape: str, people: dict[str, Person], rng: random.Random) -> dict:
    """The text of a zone and, for each piece of data, its place, its owner and its kind."""
    while phrase := re.search(rf"<({'|'.join(PHRASES)})>", shape):
        shape = shape[: phrase.start()] + rng.choice(PHRASES[phrase[1]]) + shape[phrase.end() :]
    text, truth = "", []

    def add(piece: str, owner: str = "", kind: str = "") -> None:
        nonlocal text
        if kind:
            truth.append([len(text), len(text) + len(piece), owner, kind])
        text += piece

    for rank, part in enumerate(re.split(r"<([A-Za-z]\w*(?::\w+)?)>", shape)):
        if rank % 2 == 0:
            add(part)
        elif part == "team":
            add(rng.choice(SUPPORT_TEAM), "P9", "nom")
        elif part == "job":
            add(rng.choice(JOBS))
        elif part.lower() == "organisation":
            name = rng.choice(ORGANISATIONS)
            add(name if part.islower() else name.upper(), "O", "structure")
        elif part == "town":
            add(rng.choice(TOWNS), "O", "ville")
        elif part == "office":
            number, street, rest = address(rng, 190, rng.choice(["\n", " - ", ", "]))
            add(f"{number} ")
            add(street, "O", "rue")
            add(rest)
        elif part == "digits":
            add(str(rng.randint(100, 999)))
        elif part == "recent":
            add(date(rng, 2024, 2026))
        else:
            key, form = part.split(":")
            piece, kind = people[key].write(rng, form)
            add(piece, key, kind)
    return {"text": text, "truth": truth}


def requester(kind: str | None, people: dict[str, Person], rng: random.Random) -> list[str | None]:
    """Name, address and type, as Zendesk knows them."""
    if kind is None:
        return ["La plateforme", "noreply@plateforme-inclusion.example", None]
    person = people["U1" if kind == "candidat" else "P1"]
    email = f"{in_address(person.first)}.{in_address(person.last)}@"
    if kind == "candidat":
        nickname = f"{in_address(person.last)}{rng.randint(1, 99)}"
        name = nickname if rng.random() < 0.6 else f"{person.first} {person.last}"
        return [name, email + person.provider, kind]
    form = rng.choice(["employeur_siae", "prescripteur_prescripteur-habilité", "prescripteur_orienteur"])
    return [f"{person.first} {person.last}", email + person.organisation, form]


def invent(seed: int, count: int) -> list[dict]:
    rng = random.Random(seed)
    tickets = []
    for rank in range(count):
        kind, subject, messages = SHAPES[rank % len(SHAPES)]
        people = {f"{who}{number}": someone(rng, f"{who}{number}") for who in "UP" for number in range(1, 5)}
        shapes = [("subject", "requester", subject)] * bool(subject) + [("message", *message) for message in messages]
        zones = [{"kind": place, "author": author, **write(shape, people, rng)} for place, author, shape in shapes]
        tickets.append({"requester": requester(kind, people, rng), "zones": zones})
    return tickets


def training_tickets() -> list[dict]:
    """The written tickets three times over, as they are the closest to real ones, and 2,500 invented ones."""
    return json.loads(WRITTEN.read_text()) * 3 + invent(seed=100, count=2500)
