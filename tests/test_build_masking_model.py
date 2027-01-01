"""Training and publishing the masking model: what must never be put in a bucket, or taught wrong."""

import re
import sys

import httpx
import pytest

from lib.masking import files
from scripts import build_masking_model as build

MODEL, TOKENIZER = b"modele", b"decoupage"


@pytest.fixture
def folder(mocker, tmp_path):
    """The pinned files, in place."""
    pinned = {"model.onnx": MODEL, "tokenizer.json": TOKENIZER}
    hashes = {name: files.hashlib.sha256(data).hexdigest() for name, data in pinned.items()}
    mocker.patch.object(build, "FILES", hashes)
    mocker.patch.object(build, "FOLDER", f"camembert-roles-{hashes['model.onnx'][:12]}")
    mocker.patch.object(build.config, "MODELS_DIR", tmp_path)
    mocker.patch.object(sys, "argv", ["build_masking_model", "--publish"])
    (tmp_path / build.FOLDER).mkdir()
    for name, data in pinned.items():
        (tmp_path / build.FOLDER / name).write_bytes(data)
    return tmp_path / build.FOLDER


@pytest.fixture
def upload(mocker):
    return mocker.patch.object(build.s3.models, "upload", return_value=True)


def test_both_files_are_sent_where_the_application_looks_for_them(folder, upload):
    build.main()

    assert [call.args for call in upload.call_args_list] == [
        (f"{build.FOLDER}/model.onnx", MODEL),
        (f"{build.FOLDER}/tokenizer.json", TOKENIZER),
    ]


@pytest.mark.parametrize("name", ["model.onnx", "tokenizer.json"])
@pytest.mark.parametrize("damage", ["absent", "another file"])
def test_a_model_that_is_not_the_pinned_one_is_not_published(folder, upload, name, damage):
    (folder / name).unlink()
    if damage == "another file":
        (folder / name).write_bytes(b"autre")

    with pytest.raises(SystemExit, match=f"{name} : absent, ou différent"):
        build.main()

    assert name not in [call.args[0].rpartition("/")[2] for call in upload.call_args_list]


def test_an_upload_the_bucket_refuses_stops_everything(folder, upload):
    upload.return_value = False

    with pytest.raises(SystemExit, match="dépôt refusé"):
        build.main()

    upload.assert_called_once()


def by_words(text, **_):
    """A tokenizer whose tokens are the words, known by their place."""
    places = [match.span() for match in re.finditer(r"\S+", text)]
    return {"input_ids": [text[start:end] for start, end in places], "offset_mapping": places}


def test_each_word_is_taught_with_the_role_of_the_person_it_names(mocker):
    sentence = "Théo Marchadier, 3 impasse Perdue, est suivi par Claire Morel"
    text = "mot " * 300 + sentence
    data = [
        ("Théo Marchadier", "U1", "nom"),
        ("3 impasse Perdue", "U1", "adresse"),
        ("Claire Morel", "P1", "nom"),
        ("suivi", "O", "mot"),
    ]
    truth = [[text.index(piece), text.index(piece) + len(piece), who, kind] for piece, who, kind in data]
    zones = [
        {"kind": "message", "author": "support", "text": text, "truth": truth},
        {"kind": "attachment", "author": "requester", "text": "Marchadier.pdf", "truth": [[0, 10, "U1", "nom"]]},
    ]
    ticket = {"requester": ["", "", "employeur_siae"], "zones": zones}
    mocker.patch.object(build, "training_tickets", return_value=[ticket])
    # Why: a draw this high keeps the requester's type and drops the pieces that name nobody.
    rng = mocker.Mock(random=mocker.Mock(return_value=0.9))

    ((words, labels),) = build.examples(by_words, rng)

    assert words[:3] == ["professionnel", "support", ":"]
    assert labels[:3] == [-100] * 3
    taught = {word: build.LABELS[label] for word, label in zip(words[3:], labels[3:], strict=True)}
    assert taught == {
        "mot": "O",
        **dict.fromkeys(("Théo", "Marchadier,"), "USA"),
        **dict.fromkeys(("3", "impasse", "Perdue,"), "ADR"),
        **dict.fromkeys(("est", "suivi", "par"), "O"),
        **dict.fromkeys(("Claire", "Morel"), "PRO"),
    }


def origin_gives(mocker, content):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=content))
    client = httpx.Client(transport=transport, timeout=5)
    mocker.patch.object(build.httpx, "stream", side_effect=client.stream)


def test_a_file_of_the_origin_is_used_only_with_its_pinned_hash(mocker, tmp_path):
    origin_gives(mocker, MODEL)

    build.download("config.json", files.hashlib.sha256(MODEL).hexdigest(), tmp_path)
    assert (tmp_path / "config.json").read_bytes() == MODEL

    with pytest.raises(SystemExit, match="pas le fichier attendu"):
        build.download("config.json", files.hashlib.sha256(b"autre").hexdigest(), tmp_path)


def test_a_model_trained_differently_goes_beside_the_expected_one_and_says_so(mocker, folder, capsys):
    mocker.patch.object(sys, "argv", ["build_masking_model"])
    mocker.patch.object(build, "download")

    def train(origin, built):
        built.mkdir()
        (built / "model.onnx").write_bytes(b"autre modele")
        (built / "tokenizer.json").write_bytes(TOKENIZER)

    mocker.patch.object(build, "train", side_effect=train)

    build.main()

    assert (folder / "model.onnx").read_bytes() == MODEL
    new_hash = files.hashlib.sha256(b"autre modele").hexdigest()
    assert new_hash in capsys.readouterr().out
    assert [path.read_bytes() for path in folder.parent.glob("*/model.onnx") if path.parent != folder] == [
        b"autre modele"
    ]
