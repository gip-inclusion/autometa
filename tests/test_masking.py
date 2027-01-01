"""Masking of users in support tickets: every person, number and address here is invented."""

import itertools
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Event

import numpy as np
import pytest
from botocore.exceptions import EndpointConnectionError
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace

from lib.masking import (
    MaskingUnavailable,
    OutOfTime,
    Requester,
    TicketNotMasked,
    Zone,
    client,
    files,
    mask_ticket,
    names,
    outage,
    service,
)
from lib.masking.rules import apply, find_users
from lib.masking.ticket import Found, pieces
from web import config

FIXTURES = Path(__file__).parent / "fixtures"
TICKETS = json.loads((FIXTURES / "masking_tickets.json").read_text())
# Why: neither the model nor the rules were made on these; their scores are the honest ones.
HELD_OUT = json.loads((FIXTURES / "masking_tickets_held_out.json").read_text())
# Why: read once; other tests reload the configuration with another data folder.
MODEL = config.MODELS_DIR / files.FOLDER / "model.onnx"
needs_model = pytest.mark.skipif(not MODEL.exists(), reason="name model absent (scripts/build_masking_model.py)")

NIR = "1850578006084" + "91"

# What the model finds in these texts: every name, without a word on whose it is.
PEOPLE = re.compile(
    r"Théo Marchadier|Léa Martin|Claire Morel|Jessica(?: Hochar[td])?|Karim Benslimane|BENSLIMANE Karim|Paul Roux"
    r"|Nadia Ferroul"
)


def names_in(zone):
    return [Found(*match.span(), 0.9) for match in PEOPLE.finditer(zone.text)] if zone.reads_names else []


def read_zones(zones, requester):
    spans = find_users(zones, requester, [names_in(zone) for zone in zones])
    return [apply(zone.text, found) for zone, found in zip(zones, spans, strict=True)]


def read(text, requester=Requester(type="employeur_siae"), author="requester", kind="message"):
    return read_zones([Zone(kind, author, text)], requester)[0]


def reads(zone):
    return Zone(zone["kind"], zone["author"], zone["text"]).reads_names and bool(zone["text"].strip())


def zones_of(ticket):
    return [Zone(zone["kind"], zone["author"], zone["text"]) for zone in ticket["zones"]]


# Of the users' data the fixture holds, how much is masked at least. To be raised with better rules.
USERS_MASKED = {
    ("training", "nom"): (387, 390),
    ("training", "courriel"): (41, 41),
    ("training", "pass"): (49, 49),
    ("training", "nir"): (24, 24),
    ("training", "naissance"): (28, 28),
    ("training", "telephone"): (14, 14),
    ("training", "id_interne"): (12, 12),
    ("training", "iban"): (4, 4),
    ("training", "adresse"): (11, 12),
    ("training", "ft_id"): (7, 8),
    ("held out", "nom"): (348, 369),
    ("held out", "courriel"): (33, 34),
    ("held out", "pass"): (38, 38),
    ("held out", "nir"): (16, 16),
    ("held out", "naissance"): (25, 26),
    ("held out", "telephone"): (17, 19),
    ("held out", "id_interne"): (12, 14),
    ("held out", "iban"): (2, 2),
    ("held out", "adresse"): (7, 15),
    ("held out", "ft_id"): (6, 7),
}
# Of what belongs to professionals (P) or to nobody (O), how much is touched at most.
OTHERS_MASKED = {
    ("training", "P", "nom"): (22, 335),
    ("training", "P", "telephone"): (1, 14),
    ("training", "P", "courriel"): (2, 45),
    ("training", "O", "structure"): (1, 112),
    ("training", "O", "ville"): (8, 47),
    ("training", "O", "numero"): (0, 55),
    ("held out", "P", "nom"): (43, 317),
    ("held out", "P", "telephone"): (0, 18),
    ("held out", "P", "courriel"): (3, 20),
    ("held out", "O", "structure"): (4, 117),
    ("held out", "O", "ville"): (3, 33),
    ("held out", "O", "numero"): (1, 34),
}


def score(tickets, masked):
    """By owner and kind: the users' data fully masked, the others' touched, and how many there are of each."""
    counts = {}
    for ticket, spans in zip(tickets, masked, strict=True):
        for zone, found in zip(ticket["zones"], spans, strict=True):
            for start, end, who, kind in zone["truth"]:
                covered = [
                    any(s.start <= i < s.end for s in found) for i in range(start, end) if zone["text"][i].isalnum()
                ]
                done, total = counts.get((who[0], kind), (0, 0))
                counts[who[0], kind] = (done + (all(covered) if who[0] == "U" else any(covered)), total + 1)
    return counts


@pytest.fixture(scope="module")
def measured():
    def mask(ticket):
        names = [[Found(*name) for name in zone["names"]] for zone in ticket["zones"]]
        return find_users(zones_of(ticket), Requester(*ticket["requester"]), names)

    halves = {"training": TICKETS, "held out": HELD_OUT}
    return {half: score(tickets, [mask(ticket) for ticket in tickets]) for half, tickets in halves.items()}


@pytest.mark.parametrize(("half", "kind"), USERS_MASKED)
def test_the_users_data_is_masked_as_measured(measured, half, kind):
    masked, total = measured[half]["U", kind]

    assert total == USERS_MASKED[half, kind][1]
    assert masked >= USERS_MASKED[half, kind][0]


@pytest.mark.parametrize(("half", "owner", "kind"), OTHERS_MASKED)
def test_what_belongs_to_others_stays_readable_as_measured(measured, half, owner, kind):
    masked, total = measured[half][owner, kind]

    assert total == OTHERS_MASKED[half, owner, kind][1]
    assert masked <= OTHERS_MASKED[half, owner, kind][0]


def test_no_two_people_share_a_number():
    for ticket in TICKETS + HELD_OUT:
        zones = zones_of(ticket)
        found = [[Found(*name) for name in zone["names"]] for zone in ticket["zones"]]
        people = {}
        for zone, spans in zip(ticket["zones"], find_users(zones, Requester(*ticket["requester"]), found), strict=True):
            for start, end, who, kind in zone["truth"]:
                label = next((s.label for s in spans if s.start <= start and end <= s.end), "?")
                full_name = len(zone["text"][start:end].split()) > 1
                if who[0] == "U" and kind == "nom" and full_name and "?" not in label:
                    people.setdefault(label, set()).add(who)
        assert all(len(who) == 1 for who in people.values()), ticket["id"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("PASS IAE de Théo Marchadier", "PASS IAE de T. M. [USAGER 1]"),
        (
            "Mon salarié Théo Marchadier, né le 12/03/1998, tél 06 12 34 56 78.",
            "Mon salarié T. M. [USAGER 1], né le [USAGER 1 · date de naissance], tél [USAGER 1 · téléphone].",
        ),
        (f"Son NIR : {NIR}", "Son NIR : [USAGER ? · n° de sécurité sociale]"),
        ("PASS 999992612345 à prolonger", "PASS [USAGER ? · n° de PASS] à prolonger"),
        ("Claire Morel, directrice, tél 01 99 00 12 34", "Claire Morel, directrice, tél 01 99 00 12 34"),
        ("SIRET 123 456 789 00013", "SIRET 123 456 789 00013"),
        ("Voir lea.martin%40messagerie.example", "Voir [USAGER ? · courriel]"),
        ("Voir lea.martin @ messagerie.example", "Voir [USAGER ? · courriel]"),
        ("Sa fiche : PK 1204477", "Sa fiche : PK [USAGER ? · identifiant, 7 chiffres]"),
        ("Titre de séjour n° 9912345678, valable", "Titre de séjour n° [USAGER ? · titre de séjour], valable"),
        ("N° étranger : 9912345678", "N° étranger : [USAGER ? · titre de séjour]"),
        ("Écrire à contact@asso.example", "Écrire à contact@asso.example"),
    ],
)
def test_masks_what_belongs_to_users_only(text, expected):
    assert read(text) == expected


def test_a_person_has_one_label_however_they_are_written():
    zones = [
        Zone("subject", "requester", "PASS de Mme Marchadier"),
        Zone("message", "requester", "Ma salariée Théo Marchadier. Madame MARCHADIER attend, appelez Théo."),
    ]

    assert read_zones(zones, EMPLOYER) == [
        "PASS de Mme T. M. [USAGER 1]",
        "Ma salariée T. M. [USAGER 1]. Madame T. M. [USAGER 1] attend, appelez T. M. [USAGER 1].",
    ]


def test_the_initials_of_a_requester_are_those_they_sign_with():
    requester = Requester("Titi Banlieue", "titi@messagerie.example", "candidat")

    assert read("Bonjour, je suis Léa Martin", requester) == "Bonjour, je suis L. M. [USAGER 1]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Née en 1998", "Née en [USAGER ? · date de naissance, 4 chiffres]"),
        ("Né le 3 mars 1998", "Né le [USAGER ? · date de naissance]"),
        ("Voir l'alinéa 12.03.1998 du texte", "Voir l'alinéa [USAGER ? · date de naissance · doute] du texte"),
        ("Dossier 123452612345", "Dossier [USAGER ? · n° de PASS · doute]"),
        ("Mon PASS 123452612345", "Mon PASS [USAGER ? · n° de PASS]"),
        ("Voir nord@lumiere.example", "Voir [USAGER ? · courriel · doute]"),
    ],
)
def test_a_label_shows_an_odd_shape_and_what_was_hidden_out_of_caution(text, expected):
    assert read(text) == expected


def test_a_bare_first_name_shared_by_two_near_homonyms_names_neither():
    masked = read("Mes salariées Jessica Hochart et Jessica Hochard. Pour Jessica, rien.")

    assert masked == "Mes salariées J. H. [USAGER 1] et J. H. [USAGER 2]. Pour J. [USAGER ?], rien."


@pytest.mark.parametrize(
    ("requester", "expected"),
    [
        (Requester("Léa Martin", "lea.martin@messagerie.example"), "Voir L. M. [USAGER 1]"),
        (Requester("Léa Martin", "lea.martin@asso.example"), "Voir Léa Martin"),
        (Requester("Léa Martin", "lea.martin@hotmail.it"), "Voir L. M. [USAGER 1]"),
        (Requester("Léa Martin", "lea.martin@lumiere.example"), "Voir L. M. [USAGER 1 · doute]"),
        (Requester("Léa Martin"), "Voir L. M. [USAGER 1 · doute]"),
        (Requester("Léa Martin", "lea.martin@asso.example", "candidat"), "Voir L. M. [USAGER 1]"),
        (Requester(), "Voir L. M. [USAGER 1 · doute]"),
    ],
    ids=[
        "consumer address",
        "professional address",
        "foreign consumer address",
        "unknown domain: masked",
        "no address: masked",
        "declared user",
        "unknown: masked",
    ],
)
def test_the_requester_is_masked_unless_known_as_a_professional(requester, expected):
    assert read("Voir Léa Martin", requester) == expected


EMPLOYER = Requester("Nadia Ferroul", "n.ferroul@chantier.example", "employeur_siae")
CANDIDATE = "Bonjour,\nje suis Théo Marchadier, candidat. Mon numéro : 06 39 98 12 47.\nCordialement,\nThéo Marchadier"


@pytest.mark.parametrize(
    "requester",
    [
        Requester("Théo Marchadier", "theo@yahoo.co.uk"),
        Requester("Théo Marchadier", "theo@mailo.com"),
        Requester("Théo Marchadier"),
        Requester("Théo Marchadier", "theo@chantier.example", "employeur_siae"),
    ],
    ids=["foreign provider", "small provider", "no address", "wrong form type"],
)
def test_who_says_to_be_a_candidate_is_masked(requester):
    masked = read(CANDIDATE, requester)

    assert "Marchadier" not in masked
    assert "12 47" not in masked


@pytest.mark.parametrize("requester", [Requester(), Requester("Théo Marchadier", "theo@marchadier.example")])
@pytest.mark.parametrize("thanks", ["Merci\n", "Merci,\n\n", "Merci ", "Bonne journée, merci\n"])
def test_a_signature_after_thanks_is_not_a_greeting_to_a_colleague(requester, thanks):
    masked = read(f"Bonjour,\nle bouton est gris.\n{thanks}Théo Marchadier\n06 39 98 12 47", requester)

    assert "Marchadier" not in masked
    assert "12 47" not in masked


@pytest.mark.parametrize(
    ("domain", "is_professional"),
    [
        ("ccas-vallorne.fr", True),
        ("travail.gouv.fr", True),
        ("asso.example", True),
        ("mission-locale.example", True),
        ("les-ateliers.example", True),
        ("pays-services.example", True),
        ("passerelle-emploi.example", True),
        ("centre-social.example", True),
        ("disroot.org", False),
        ("marchadier.org", False),
        ("deauville.net", False),
        ("famille-dupuis-villeneuve.fr", False),
        ("seniorsocial.net", False),
        ("jardinier-paul.fr", False),
    ],
)
def test_only_the_whole_words_of_an_organisation_prove_a_professional_domain(domain, is_professional):
    assert (Requester("Léa Martin", f"lea@{domain}").role == "professional") is is_professional


@pytest.mark.parametrize(
    "text",
    [
        "Mon salarié Karim Benslimane attend. Son mail : karim.benslimane@hotmail.it",
        "Mon salarié Karim Benslimane (karim@structure.example) attend.",
        "J'ai vu avec Karim Benslimane, il n'arrive pas à se connecter à son compte candidat",
        "Contactez Karim Benslimane au 06 39 98 12 47",
        "Karim Benslimane, tuteur : Paul Roux, embauché le 3 mars",
        "De : Karim Benslimane <karim@structure.example>\nBonjour, je suis candidat",
    ],
)
def test_a_user_is_masked_whatever_professional_clue_stands_near(text):
    masked = read(text, EMPLOYER)

    assert not re.search(r"karim|benslimane|12 47", masked, re.I)


@pytest.mark.parametrize(("certainty", "is_masked"), [(0.97, True), (0.9, False)])
@pytest.mark.parametrize("text", ["Voir avec {} pour son arrêt maladie", "J'ai vu avec {}, il veut partir"])
def test_one_professional_clue_does_not_outweigh_a_model_sure_of_a_user(text, certainty, is_masked):
    text = text.format("Karim Benslimane")
    start = text.index("Karim")
    seen = Found(start, start + 16, certainty, certainty, 1 - certainty)

    spans = find_users([Zone("message", "requester", text)], EMPLOYER, [[seen]])[0]

    assert ("Benslimane" not in apply(text, spans)) is is_masked


@pytest.mark.parametrize(("name", "initials"), [("Сергей Иванов", "С. И. "), ("محمد العربي", ""), ("王小明", "")])
def test_masks_a_name_in_another_script(name, initials):
    assert read(f"{name} a perdu son pass", EMPLOYER) == f"{initials}[USAGER 1] a perdu son pass"


@pytest.mark.parametrize(
    "separator", ["\u202f", "\u2009", "\t", "\u200b", "–", "\u2011", "_", "·", ",", "\n", "   ", "/"], ids=ascii
)
@pytest.mark.parametrize(
    "number", ["PASS 99999 29 12345", "sécurité sociale 1 98 03 75 116 042", "Portable du salarié 06 39 98 12 47"]
)
def test_masks_a_number_whatever_cuts_it(number, separator):
    label, digits = re.match(r"(\D+)(.+)", number).groups()

    masked = read(f"{label}{digits.replace(' ', separator)} merci", EMPLOYER)

    assert not re.search(r"\d", masked)


def test_a_mask_covers_accents_written_apart():
    text = "Le salarié The\u0301o Marchadier attend"

    spans = find_users([Zone("message", "requester", text)], EMPLOYER, [[Found(11, 27, 0.9)]])[0]

    assert apply(text, spans) == "Le salarié T. M. [USAGER 1] attend"


@pytest.mark.parametrize("field", ["field:Email et/ou ID candidat", "field:"])
def test_masks_a_name_typed_in_a_field(field):
    zones = [Zone(field, "requester", "BENSLIMANE Karim"), Zone("message", "requester", "Son pass ne marche pas")]

    assert read_zones(zones, EMPLOYER)[0] == "B. K. [USAGER 1 · doute]"


def test_a_person_in_the_organisation_field_is_masked():
    zones = [
        Zone("field:Nom structure", "requester", "Karim Benslimane"),
        Zone("message", "requester", "Le candidat Karim Benslimane est arrivé"),
    ]

    assert read_zones(zones, EMPLOYER) == ["K. B. [USAGER 1]", "Le candidat K. B. [USAGER 1] est arrivé"]


@pytest.mark.parametrize(
    "text",
    [
        "Mon PASS n'arrive pas.\nCordialement,\nNadia Ferroul\nResponsable\n01 99 00 12 34",
        "Inviter ma collègue Claire Morel, claire.morel@chantier.example",
        "Montant : 1 234,50 €",
    ],
)
def test_what_belongs_to_professionals_stays_readable(text):
    assert read(text, EMPLOYER) == text


FAR = "Pôle insertion, bâtiment C, deuxième étage, escalier de gauche, ouvert le matin du lundi au vendredi. " * 2


# Why: these forms come from real tickets, where each kept professionals readable; no ticket of the fixtures has them.
@pytest.mark.parametrize(
    ("text", "author"),
    [
        (f"Cordialement,\nNadia Ferroul\n{FAR}\n02 99 00 12 34\n{FAR}", "requester"),
        ("Son adresse : nord@lumiere.example, SIRET 123 456 789 00013", "requester"),
        (f"Demandeur : pôle nord - Téléphone : 01 99 00 12 34\n{FAR}", "requester"),
        (f"Claire Morel, directrice, suit cela. {FAR}Elle est joignable au 06 39 98 12 47.\n{FAR}", "requester"),
        ("Bonne journée, voir le compte de Claire Morel\nSupport technique", "requester"),
        ("La demande a été faite par Claire Morel hier", "requester"),
        ("Rendez-vous au Centre Social et Culturel Paul Roux demain", "requester"),
        ("Voir https://www.legifrance.gouv.fr/codes/article_lc/LEGIARTI000037388731", "note"),
        ("Voir https://emplois.inclusion.beta.gouv.fr/admin/companies/company/123456789012", "note"),
    ],
    ids=[
        "phone far down a signature",
        "address beside a SIRET",
        "phone of a request form",
        "a colleague who can be reached",
        "support technique",
        "done by someone",
        "organisation named after a person",
        "number in the link of another site",
        "number in the link of an organisation",
    ],
)
def test_a_professional_stays_readable_in_the_forms_of_real_tickets(text, author):
    assert read(text, EMPLOYER, author) == text


FAKE_SERVICE = """
import fcntl, os, re, sys, time
from pathlib import Path
from lib.masking import service
from lib.masking.ticket import Found
service.REQUEST_SEC = 0.5
path, reads, starts = map(Path, sys.argv[1:])
def find(text, author, requester_type):
    reads.open("a").write("x")
    if "BOOM" in text: raise ValueError(text)
    if "STUCK" in text: re.match(r"(a+)+$", "a" * 60 + "b")
    if "SLOW" in text: time.sleep(0.2)
    if "KILLED" in text: os._exit(1)
    at = text.find("Théo Marchadier")
    return [Found(at, at + 15, 0.9)] if at >= 0 else []
lock = path.with_suffix(".lock").open("a")
try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError: service.tell_ready(); sys.exit()
lock.write(str(os.getpid())); lock.flush()
starts.open("a").write("x")
service.serve(path, find, service.tell_ready)
"""


@pytest.fixture
def run_dir(mocker):
    # Why: a Unix socket's path is limited to about 100 characters, which pytest's folders pass on macOS.
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        mocker.patch.object(config, "WORKDIR_ROOT", Path(folder))
        yield outage.private_run_dir()


@pytest.fixture
def alert(mocker):
    return mocker.patch.object(outage.alerts, "notify_alert_channel")


@pytest.fixture
def shared(mocker, tmp_path, run_dir):
    """A masking process with an instant model, on its own socket; counts its starts and readings."""
    reads, starts = tmp_path / "reads", tmp_path / "starts"
    started = []

    def launch(path, deadline):
        process = subprocess.Popen(
            [sys.executable, "-c", FAKE_SERVICE, str(path), str(reads), str(starts)],
            cwd=config.BASE_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        started.append(process)
        process.stdout.read(1)

    mocker.patch.object(client, "launch", side_effect=launch)
    yield starts
    for process in started:
        process.kill()
        process.wait()
        process.stdout.close()


def ask(text, **options):
    return mask_ticket([Zone("message", "requester", text)], Requester(type="employeur_siae"), [], **options).texts[0]


def test_readers_at_the_same_time_share_one_process(shared):
    with ThreadPoolExecutor(6) as readers:
        masked = list(readers.map(ask, [f"Le salarié Théo Marchadier, dossier {n}" for n in range(6)]))

    assert masked == [f"Le salarié T. M. [USAGER 1], dossier {n}" for n in range(6)]
    assert shared.read_text() == "x"


def test_an_error_on_a_ticket_refuses_it_without_quoting_it_and_keeps_the_process(shared, alert):
    with pytest.raises(TicketNotMasked, match="^ValueError$"):
        ask("BOOM Théo Marchadier")

    assert ask("rien") == "rien"
    assert shared.read_text() == "x"
    alert.assert_not_called()


def test_a_stuck_ticket_is_refused_and_does_not_block_the_others(shared):
    ask("rien")
    with ThreadPoolExecutor(3) as readers:
        stuck = readers.submit(ask, "STUCK")
        time.sleep(0.1)
        others = [readers.submit(ask, f"dossier {n}") for n in range(2)]

        assert [other.result() for other in others] == ["dossier 0", "dossier 1"]
        with pytest.raises(TicketNotMasked, match="trop long"):
            stuck.result()
    assert shared.read_text() == "x"


def test_a_short_ticket_does_not_wait_for_the_end_of_a_long_one(shared):
    ask("rien")
    with ThreadPoolExecutor(1) as readers:
        long = readers.submit(ask, "SLOW mot " * 1000)
        time.sleep(0.1)

        assert ask("dossier 1") == "dossier 1"
        assert not long.done()
        long.result()


def test_a_ticket_still_being_read_at_the_deadline_is_out_of_time_and_no_outage(shared, alert):
    ask("rien")

    with pytest.raises(OutOfTime):
        ask("SLOW mot " * 1000, deadline=time.monotonic() + 0.5)

    assert ask("rien") == "rien"
    alert.assert_not_called()


def test_an_answer_whose_time_is_already_over_blames_neither_the_ticket_nor_the_process(shared, alert):
    with pytest.raises(OutOfTime):
        ask("dossier 1", deadline=time.monotonic() - 1)

    alert.assert_not_called()


def test_a_stuck_process_is_ended_by_the_reader_it_left_without_answer(shared, alert, mocker):
    mocker.patch.object(client, "REQUEST_SEC", -4.8)
    ask("rien")
    stuck = client.process_id()
    os.kill(stuck, signal.SIGSTOP)

    with pytest.raises(MaskingUnavailable, match="did not answer"):
        ask("dossier 1", deadline=time.monotonic() + 0.5)

    assert outage.last_cause() == "the masking process did not answer"
    alert.assert_called_once()
    assert ask("dossier 2") == "dossier 2"
    assert client.process_id() != stuck


def test_a_process_silent_for_too_short_to_tell_is_left_alone(shared, alert):
    ask("rien")
    slow = client.process_id()
    os.kill(slow, signal.SIGSTOP)

    with pytest.raises(OutOfTime):
        ask("dossier 1", deadline=time.monotonic() + 0.5)

    os.kill(slow, signal.SIGCONT)
    assert client.process_id() == slow
    alert.assert_not_called()


def test_a_process_still_loading_is_never_taken_for_stuck(run_dir, alert, mocker):
    mocker.patch.object(client, "REQUEST_SEC", -5)
    mocker.patch.object(client, "process_id", return_value=1)
    kill = mocker.patch.object(client.os, "kill")

    with pytest.raises(MaskingUnavailable, match="still starting"):
        ask("dossier 1", deadline=time.monotonic() + 0.3)

    kill.assert_not_called()


def test_a_process_stopped_while_a_reader_waits_is_started_again(shared, tmp_path):
    ask("rien")
    with ThreadPoolExecutor(1) as readers:
        waiting = readers.submit(ask, "SLOW dossier 1")
        while (tmp_path / "reads").read_text() == "x":
            time.sleep(0.01)
        os.kill(client.process_id(), signal.SIGKILL)

        assert waiting.result() == "SLOW dossier 1"
    assert shared.read_text() == "xx"


def test_a_ticket_that_stops_the_process_each_time_is_refused(shared, alert):
    with pytest.raises(MaskingUnavailable, match="stopped three times"):
        ask("KILLED")

    assert ask("rien") == "rien"


@pytest.mark.parametrize("answer", [b"", b'{"done": {"tex'], ids=["none", "cut short"])
def test_a_broken_answer_is_never_given_nor_raised_as_it_is(run_dir, alert, mocker, answer):
    link = mocker.patch.object(client.socket, "socket").return_value.__enter__.return_value
    link.recv.side_effect = [answer, b""] * 3 if answer else [b""] * 3

    with pytest.raises(MaskingUnavailable):
        ask("dossier 1")


def test_a_full_waiting_line_is_waited_for(shared, mocker):
    ask("rien")
    full = [BlockingIOError(), client.exchange]
    mocker.patch.object(
        client, "exchange", side_effect=[full[0], {"done": []}, full[0], {"done": {"texts": [""], "labels": [[]]}}]
    )

    assert ask("dossier 1") == ""


def test_any_system_error_becomes_a_refusal(run_dir, alert, mocker):
    mocker.patch.object(client, "exchange", side_effect=OSError(24, "Too many open files"))

    with pytest.raises(MaskingUnavailable, match="OSError"):
        ask("dossier 1")


def test_half_a_surrogate_pair_does_not_refuse_the_ticket(shared):
    assert ask("Bonjour \ud83d") == "Bonjour ?"


def test_a_process_that_cannot_start_says_why_and_alerts_the_team_once(run_dir, alert, monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("S3_BUCKET", "")

    for _ in range(2):
        with pytest.raises(MaskingUnavailable, match="model.onnx is absent and no bucket is configured"):
            ask("Théo Marchadier")

    alert.assert_called_once()
    assert "no bucket is configured" in alert.call_args.args[0]
    assert "no bucket is configured" in outage.last_cause()


def test_a_missing_word_list_is_a_failure_to_start_and_not_a_refused_ticket(run_dir, mocker):
    mocker.patch.object(service.sys, "argv", ["service", str(run_dir / "s.sock")])
    mocker.patch.object(service, "words", side_effect=FileNotFoundError("words.txt"))
    serve = mocker.patch.object(service, "serve")

    with pytest.raises(FileNotFoundError):
        service.main()

    serve.assert_not_called()


def test_an_outage_that_ends_is_forgotten(shared, alert):
    outage.record("the model is missing")

    ask("rien")

    assert outage.last_cause() == ""


def test_each_cause_is_told_once_a_day_even_when_they_alternate(run_dir, alert, mocker):
    today = mocker.patch.object(outage, "date").today
    today.return_value = date(2026, 12, 31)
    for cause in ("a", "b") * 5:
        outage.record(cause)
    assert alert.call_count == 2

    today.return_value = date(2027, 1, 1)
    outage.record("b")

    assert alert.call_count == 3


def test_a_folder_open_to_others_is_refused(run_dir, alert):
    run_dir.chmod(0o755)

    with pytest.raises(MaskingUnavailable, match="open to other users"):
        ask("dossier 1")


def test_a_model_file_that_is_not_the_pinned_one_is_never_kept(mocker, tmp_path):
    mocker.patch.object(config, "MODELS_DIR", tmp_path)
    mocker.patch.object(files.s3.models, "stream", return_value=iter([b"autre chose"]))

    with pytest.raises(files.ModelMissing, match="pinned hash"):
        files.fetch_model()

    assert not list((tmp_path / files.FOLDER).iterdir())


@pytest.mark.parametrize(
    "answer", [{"return_value": None}, {"side_effect": EndpointConnectionError(endpoint_url="https://s3.example")}]
)
def test_a_model_absent_from_the_bucket_is_said(mocker, tmp_path, answer):
    mocker.patch.object(config, "MODELS_DIR", tmp_path)
    mocker.patch.object(files.s3.models, "stream", **answer)

    with pytest.raises(files.ModelMissing):
        files.fetch_model()


def test_downloads_the_model_once(mocker, tmp_path):
    content = b"modele"
    pinned = {"model.onnx": files.hashlib.sha256(content).hexdigest()}
    mocker.patch.object(config, "MODELS_DIR", tmp_path)
    mocker.patch.object(files, "FILES", pinned)
    stream = mocker.patch.object(files.s3.models, "stream", return_value=iter([content]))

    files.fetch_model()
    folder = files.fetch_model()

    assert (folder / "model.onnx").read_bytes() == content
    assert stream.call_count == 1


def test_pieces_cover_the_whole_text_in_order():
    text = "mot " * 600 + "\n" + "x" * 2000

    found = list(pieces(text))

    assert "".join(piece for _, piece in found) == text


@pytest.mark.parametrize("length", range(700, 900, 7))
def test_a_name_over_two_lines_is_whole_in_one_piece(length):
    text = "mot " * 40 + "\n" + "x" * (length - 161) + "\nKarim\nBenslimane\n" + "suite " * 100

    found = list(pieces(text))

    assert any("Karim\nBenslimane" in piece for _, piece in found)
    assert all(text[start : start + len(piece)] == piece for start, piece in found)


def test_the_name_finder_works_with_the_installed_libraries(mocker, tmp_path):
    """Without the real model, which the CI does not have: a tokenizer of three words, and a model that names one."""
    vocabulary = {"[UNK]": 0, "Bonjour": 1, "Marchadier": 2}
    tokenizer = Tokenizer(WordLevel(vocabulary, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = Whitespace()
    tokenizer.save(str(tmp_path / "tokenizer.json"))
    session = mocker.patch.object(names.onnxruntime, "InferenceSession").return_value
    session.run.side_effect = lambda _, inputs: [
        np.array([[[0, 0, 9, 0, 0] if token == 2 else [9, 0, 0, 0, 0] for token in inputs["input_ids"][0]]], float)
    ]

    found = names.NameFinder(tmp_path).find("Bonjour Marchadier")

    assert [(name.start, name.end) for name in found] == [(8, 18)]


@needs_model
def test_with_the_model_users_are_masked_as_measured():
    finder = names.NameFinder(MODEL.parent)
    tickets = TICKETS[:20]

    def mask(find):
        return [
            find_users(
                zones_of(ticket),
                Requester(*ticket["requester"]),
                [find(zone, ticket["requester"][2]) for zone in ticket["zones"]],
            )
            for ticket in tickets
        ]

    measured = score(tickets, mask(lambda zone, _: [Found(*name) for name in zone["names"]]))
    found = score(
        tickets, mask(lambda zone, kind: finder.find(zone["text"], zone["author"], kind) if reads(zone) else [])
    )

    assert found["U", "nom"][0] >= measured["U", "nom"][0]
    assert found["P", "nom"][0] <= measured["P", "nom"][0] + 1


@needs_model
def test_a_name_after_the_models_token_limit_is_still_read():
    finder = names.NameFinder(MODEL.parent)
    text = "7;" * 280 + "\nBonjour, je vous écris pour Théo Marchadier, qui travaille chez nous depuis lundi."

    assert [text[name.start : name.end] for name in finder.find(text)] == ["Théo Marchadier"]


@needs_model
def test_the_real_process_masks_a_ticket(monkeypatch, run_dir):
    # Why: tests/test_uploads.py points the whole session, and the process started here, to an empty data folder.
    monkeypatch.setenv("DATA_DIR", str(MODEL.parents[2]))
    try:
        masked = mask_ticket([Zone("message", "requester", "Bonjour, le PASS de Théo Marchadier ?")], Requester(), [])
    finally:
        os.kill(client.process_id(), signal.SIGKILL)

    assert masked.texts == ["Bonjour, le PASS de T. M. [USAGER 1] ?"]
    assert masked.labels == [["T. M. [USAGER 1]"]]


def test_names_are_looked_for_in_sentences_and_free_fields_with_who_writes_them(run_dir, mocker):
    asked = mocker.patch.object(
        client, "exchange", side_effect=[{"done": []}] * 2 + [{"done": {"texts": [], "labels": []}}]
    )
    zones = [
        Zone("field:", "requester", "a"),
        Zone("field:Nom structure", "requester", "b"),
        Zone("attachment", "requester", "c"),
        Zone("message", "support", "d"),
    ]

    mask_ticket(zones, Requester(type="candidat"), [])

    assert [json.loads(call.args[1]).get("piece") for call in asked.call_args_list] == [
        ["a", "requester", "candidat"],
        ["d", "support", "candidat"],
        None,
    ]


def test_the_application_starts_without_the_model_and_the_team_knows(mocker, caplog, run_dir, alert):
    mocker.patch.object(files, "fetch_model", side_effect=files.ModelMissing("absent"))

    files.prefetch(Event())

    assert "Zendesk tickets will be withheld" in caplog.text
    alert.assert_called_once()
    assert outage.last_cause() == "ModelMissing: absent"


def test_without_a_bucket_the_model_is_said_absent(mocker, tmp_path):
    mocker.patch.object(config, "MODELS_DIR", tmp_path)
    mocker.patch.object(config, "S3_BUCKET", "")

    with pytest.raises(files.ModelMissing, match="no bucket is configured"):
        files.fetch_model()


def test_a_download_stops_with_the_application_and_alerts_nobody(mocker, tmp_path, alert):
    stop = Event()
    mocker.patch.object(config, "MODELS_DIR", tmp_path)

    def endless():
        while True:
            yield b"x"
            stop.set()

    mocker.patch.object(files.s3.models, "stream", return_value=endless())

    files.prefetch(stop)

    alert.assert_not_called()
    assert not list((tmp_path / files.FOLDER).iterdir())


def test_a_download_that_never_ends_is_given_up(mocker, tmp_path):
    mocker.patch.object(config, "MODELS_DIR", tmp_path)
    mocker.patch.object(files.s3.models, "stream", return_value=itertools.repeat(b"x"))
    mocker.patch.object(files.time, "monotonic", side_effect=itertools.count(step=100))

    with pytest.raises(files.ModelMissing, match="interrupted"):
        files.fetch_model()


def test_reading_zendesk_does_not_load_the_model_in_the_reader():
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, lib.zendesk, lib.masking.files; print('onnxruntime' in sys.modules)"],
        cwd=config.BASE_DIR,
        capture_output=True,
        text=True,
        check=True,
    )

    assert loaded.stdout.strip() == "False"
