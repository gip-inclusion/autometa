"""Masking of users in support tickets: every person, number and address here is invented."""

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest
from botocore.exceptions import EndpointConnectionError
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace

from lib.masking import MaskingUnavailable, Requester, Zone, client, files, mask_ticket, names, service
from lib.masking.rules import apply, find_users
from lib.masking.ticket import Found
from web import config

TICKETS = json.loads((Path(__file__).parent / "fixtures" / "masking_tickets.json").read_text())
# Why: read once; other tests reload the configuration with another data folder.
MODEL = config.MODELS_DIR / files.FOLDER / "model.onnx"
needs_model = pytest.mark.skipif(not MODEL.exists(), reason="name model absent (scripts/build_masking_model.py)")

NIR = "1850578006084" + "91"


def read(text, requester=Requester(type="employeur_siae"), author="requester", kind="message"):
    zone = Zone(kind, author, text)
    return apply(text, find_users([zone], requester)[0])


def zones_of(ticket):
    return [Zone(zone["kind"], zone["author"], zone["text"]) for zone in ticket["zones"]]


# Smallest number of the users' data masked, by kind, out of those the fixture holds. Raise them with better rules.
USERS_MASKED = {
    "nom": (384, 390),
    "courriel": (41, 41),
    "pass": (49, 49),
    "nir": (24, 24),
    "naissance": (28, 28),
    "telephone": (14, 14),
    "id_interne": (12, 12),
    "iban": (4, 4),
    "adresse": (11, 12),
    "ft_id": (7, 8),
}
# Largest number of the others' data touched by mistake.
OTHERS_MASKED = {
    ("P", "nom"): (20, 335),
    ("P", "telephone"): (2, 14),
    ("P", "courriel"): (0, 45),
    ("O", "structure"): (4, 112),
    ("O", "numero"): (0, 55),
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
    masked = [
        find_users(zones_of(t), Requester(*t["requester"]), [[Found(*name) for name in z["names"]] for z in t["zones"]])
        for t in TICKETS
    ]
    return score(TICKETS, masked)


@pytest.mark.parametrize("kind", USERS_MASKED)
def test_the_users_data_is_masked_as_measured(measured, kind):
    masked, total = measured["U", kind]

    assert total == USERS_MASKED[kind][1]
    assert masked >= USERS_MASKED[kind][0]


@pytest.mark.parametrize("owner_and_kind", OTHERS_MASKED)
def test_what_belongs_to_others_stays_readable_as_measured(measured, owner_and_kind):
    masked, total = measured[owner_and_kind]

    assert total == OTHERS_MASKED[owner_and_kind][1]
    assert masked <= OTHERS_MASKED[owner_and_kind][0]


def test_no_two_people_share_a_number():
    for ticket in TICKETS:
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
        ("PASS IAE de Théo Marchadier", "PASS IAE de [USAGER 1]"),
        (
            "Mon salarié Théo Marchadier, né le 12/03/1998, tél 06 12 34 56 78.",
            "Mon salarié [USAGER 1], né le [USAGER 1 · date de naissance], tél [USAGER 1 · téléphone].",
        ),
        (f"Son NIR : {NIR}", "Son NIR : [USAGER ? · n° de sécurité sociale]"),
        ("PASS 999992612345 à prolonger", "PASS [USAGER ? · n° de PASS] à prolonger"),
        ("Claire Morel, directrice, tél 01 99 00 12 34", "Claire Morel, directrice, tél 01 99 00 12 34"),
        ("SIRET 123 456 789 00013", "SIRET 123 456 789 00013"),
        ("Voir lea.martin%40messagerie.example", "Voir [USAGER ? · courriel]"),
        ("Écrire à contact@asso.example", "Écrire à contact@asso.example"),
    ],
)
def test_masks_what_belongs_to_users_only(text, expected):
    assert read(text) == expected


def test_a_bare_first_name_shared_by_two_near_homonyms_names_neither():
    masked = read("Mes salariées Jessica Hochart et Jessica Hochard. Pour Jessica, rien.")

    assert masked == "Mes salariées [USAGER 1] et [USAGER 2]. Pour [USAGER ?], rien."


@pytest.mark.parametrize(
    ("requester", "expected"),
    [
        (Requester("Léa Martin", "lea.martin@messagerie.example"), "Voir [USAGER 1]"),
        (Requester("Léa Martin", "lea.martin@asso.example"), "Voir Léa Martin"),
        (Requester("Léa Martin", "lea.martin@asso.example", "candidat"), "Voir [USAGER 1]"),
        (Requester(), "Voir [USAGER 1]"),
    ],
    ids=["consumer address", "professional address", "declared user", "unknown: masked"],
)
def test_the_requester_is_masked_unless_known_as_a_professional(requester, expected):
    assert read("Voir Léa Martin", requester) == expected


FAKE_SERVICE = """
import sys, time
from pathlib import Path
from lib.masking import service
from lib.masking.ticket import Found
service.TICKET_SEC = 0.5
def find(text):
    Path(sys.argv[2]).open("a").write("x")
    if "BOOM" in text: raise ValueError(text)
    while "STUCK" in text: pass
    return []
import fcntl
lock = Path(sys.argv[1]).with_suffix(".lock").open("a")
try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError: service.tell_ready(); sys.exit()
Path(sys.argv[3]).open("a").write("x")
service.serve(Path(sys.argv[1]), find, service.tell_ready)
"""


@pytest.fixture
def shared(mocker, tmp_path):
    """A masking process with an instant model, on its own socket; counts its starts and readings."""
    # Why: a Unix socket's path is limited to about 100 characters, which pytest's folders pass on macOS.
    folder = Path("/tmp") / f"masking-test-{os.getpid()}"
    folder.mkdir(mode=0o700, exist_ok=True)
    path, reads, starts = folder / "s.sock", tmp_path / "reads", tmp_path / "starts"
    started = []

    def launch(deadline):
        process = subprocess.Popen(
            [sys.executable, "-c", FAKE_SERVICE, str(path), str(reads), str(starts)],
            cwd=config.BASE_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        started.append(process)
        return bool(process.stdout.read(1))

    mocker.patch.object(client, "socket_path", return_value=path)
    mocker.patch.object(client, "launch", side_effect=launch)
    yield starts
    for process in started:
        process.kill()
        process.wait()
        process.stdout.close()
    for file in folder.iterdir():
        file.unlink()
    folder.rmdir()


def ask(text):
    return mask_ticket([Zone("message", "requester", text)], Requester(type="employeur_siae"), []).texts[0]


def test_readers_at_the_same_time_share_one_process(shared):
    with ThreadPoolExecutor(6) as readers:
        masked = list(readers.map(ask, [f"Le salarié Théo Marchadier, dossier {n}" for n in range(6)]))

    assert masked == [f"Le salarié [USAGER 1], dossier {n}" for n in range(6)]
    assert shared.read_text() == "x"


def test_an_error_on_a_ticket_refuses_it_without_quoting_it_and_spares_the_next(shared):
    with pytest.raises(MaskingUnavailable) as refusal:
        ask("BOOM Théo Marchadier")

    assert "Marchadier" not in str(refusal.value)
    assert ask("rien") == "rien"


def test_a_stuck_ticket_is_refused_and_does_not_block_the_others(shared):
    ask("rien")
    with ThreadPoolExecutor(3) as readers:
        stuck = readers.submit(ask, "STUCK")
        time.sleep(0.1)
        others = [readers.submit(ask, f"dossier {n}") for n in range(2)]

        assert [other.result() for other in others] == ["dossier 0", "dossier 1"]
        with pytest.raises(MaskingUnavailable):
            stuck.result()


def test_half_a_surrogate_pair_does_not_refuse_the_ticket(shared):
    assert ask("Bonjour \ud83d") == "Bonjour ?"


def test_a_process_that_cannot_start_refuses_at_once(shared, mocker):
    mocker.patch.object(client, "launch", return_value=False)

    with pytest.raises(MaskingUnavailable):
        ask("Théo Marchadier")


def test_a_folder_open_to_others_is_refused(mocker, tmp_path):
    mocker.patch.object(config, "WORKDIR_ROOT", tmp_path)
    (tmp_path / f"autometa-masking-{os.getuid()}").mkdir(mode=0o755)

    with pytest.raises(MaskingUnavailable):
        client.run_dir()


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

    found = list(names.pieces(text))

    assert "".join(piece for _, piece in found) == text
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
            find_users(zones_of(ticket), Requester(*ticket["requester"]), [find(zone) for zone in ticket["zones"]])
            for ticket in tickets
        ]

    measured = score(tickets, mask(lambda zone: [Found(*name) for name in zone["names"]]))
    found = score(tickets, mask(lambda zone: finder.find(zone["text"]) if zone["text"].strip() else []))

    assert found["U", "nom"][0] >= measured["U", "nom"][0]
    assert found["P", "nom"][0] <= measured["P", "nom"][0] + 1


@needs_model
def test_a_name_after_the_models_token_limit_is_still_read():
    finder = names.NameFinder(MODEL.parent)
    text = "7;" * 280 + "\nBonjour, je vous écris pour Théo Marchadier, qui travaille chez nous depuis lundi."

    assert [text[name.start : name.end] for name in finder.find(text)] == ["Théo Marchadier"]


@needs_model
def test_the_real_process_masks_a_ticket(monkeypatch):
    # Why: tests/test_uploads.py points the whole session, and the process started here, to an empty data folder.
    monkeypatch.setenv("DATA_DIR", str(MODEL.parents[2]))
    masked = mask_ticket([Zone("message", "requester", "Bonjour, le PASS de Théo Marchadier ?")], Requester(), [])

    assert masked.texts == ["Bonjour, le PASS de [USAGER 1] ?"]
    assert masked.labels == [["[USAGER 1]"]]


def test_the_service_reads_names_in_sentences_only():
    read_texts = []
    zones = [["field:", "requester", "a"], ["attachment", "requester", "b"], ["message", "requester", "c"]]

    service.mask(
        {"zones": zones, "requester": ["", "", None], "staff": []},
        lambda text: read_texts.append(text) or [],
    )

    assert read_texts == ["c"]


def test_the_application_starts_without_the_model(mocker, caplog):
    mocker.patch.object(files, "fetch_model", side_effect=files.ModelMissing("absent"))

    files.prefetch()

    assert "Zendesk tickets will be withheld" in caplog.text


def test_reading_zendesk_does_not_load_the_model_in_the_reader():
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, lib.zendesk, lib.masking.files; print('onnxruntime' in sys.modules)"],
        cwd=config.BASE_DIR,
        capture_output=True,
        text=True,
        check=True,
    )

    assert loaded.stdout.strip() == "False"
