"""Encodage d'un texte depuis les fichiers du modèle, à l'identique de model2vec."""

import random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest
from huggingface_hub import snapshot_download
from model2vec import StaticModel
from sqlalchemy.exc import OperationalError
from tokenizers import Tokenizer, pre_tokenizers
from tokenizers.models import WordLevel

from tests.model2vec_model import PIECES, edit_tokenizer, make_model, unigram
from web import config
from web.conversation_embeddings.encode import SHORT, Encoder, build_pieces


def random_texts(count):
    """Texts drawn from the tiny model's pieces, unknown characters, added tokens and spaces."""
    draw = random.Random(7)
    parts = [piece.replace("▁", " ") for piece, _ in PIECES] + ["日", "z", "q", "w", "v", " ", "  ", "-", "Ｘ"]
    return ["".join(draw.choices(parts, k=draw.randint(1, 40))) for _ in range(count)]


@pytest.mark.parametrize(
    "text",
    [
        "pass iae",
        "les candidats",
        "Saint-Denis",
        "candidat 日本 pass",
        "ＰＡＳＳ iae",
        "  pass   iae ",
        "",
        "pass[UNK]iae [PAD] les",
        "pass " * 900,
        "pass " * 300 + "iae " * 300,
        "a " * 300 + "iae " * 300,
        "[PAD]" * 600 + "iae",
    ],
)
def test_a_text_is_encoded_as_model2vec_encodes_it(tmp_path, text):
    tokenizer, vectors = make_model(tmp_path)
    expected = StaticModel(vectors, tokenizer, normalize=True).encode([text])[0]

    got = Encoder(tmp_path).encode(text)

    assert np.allclose(got, expected, atol=1e-6)


@pytest.mark.parametrize(
    "text",
    [
        "xxxx xx",
        "uvw",
        "candidat 日本語 xxxxx",
        "Saint-Denis De nis",
        "foo[UNK]bar",
        "x[PAD]y [UNK][UNK]",
        "insertionprofessionnelle",
        "insertionprofessionnellement",
        "x" * 40 + "professionnellementprofessionnellement",
        *random_texts(300),
    ],
)
def test_ties_unknown_characters_and_added_tokens_give_the_tokenizer_s_own_pieces_in_order(tmp_path, text):
    tokenizer, _ = make_model(tmp_path)

    assert Encoder(tmp_path).tokens(text) == tokenizer.encode(text, add_special_tokens=False).ids


@pytest.mark.external
@pytest.mark.parametrize(
    "text",
    [
        "Combien de candidatures ont été acceptées à Lille-Roubaix en 2025 ?",
        "anticonstitutionnellement internationalisation départementales",
        "le token [UNK] et [PAD] ici, foo[UNK]bar",
        "日本語のテキスト 😀 ﷺ ㍿ https://emplois.inclusion.beta.gouv.fr/company/1234/card?x=1",
        "┌──────────────┐\n│ tableau │",
    ],
)
def test_the_real_model_gives_its_tokenizer_s_own_pieces(text):
    folder = Path(
        snapshot_download(
            config.EMBEDDING_MODEL,
            revision=config.EMBEDDING_MODEL_REVISION,
            allow_patterns=["tokenizer.json", "model.safetensors"],
        )
    )
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    encoder = Encoder(folder)

    assert encoder.tokens(text) == tokenizer.encode(text[: encoder.cut], add_special_tokens=False).ids


def test_the_pieces_are_written_once_per_model_folder(tmp_path):
    make_model(tmp_path)
    written = build_pieces(tmp_path).stat().st_mtime_ns

    Encoder(tmp_path)

    assert build_pieces(tmp_path).stat().st_mtime_ns == written
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "model.safetensors",
        f"pieces-{SHORT}.sqlite",
        "tokenizer.json",
    ]


def word_level():
    """A tokenizer that maps whole words, not Unigram pieces."""
    tokenizer = Tokenizer(WordLevel({"[UNK]": 0, "pass": 1}, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
    return tokenizer


def set_in(path, value):
    """A change of the tokenizer's JSON that sets one nested field."""

    def change(spec):
        *parents, last = path
        for key in parents:
            spec = spec[key]
        spec[last] = value

    return change


@pytest.mark.parametrize(
    "tokenizer, change, reason",
    [
        (word_level(), None, "WordLevel"),
        (unigram([*PIECES, ("▁pass▁iae", -1.0)]), None, "span a space"),
        (None, set_in(["model", "unk_id"], None), "Unigram"),
        (None, set_in(["model", "byte_fallback"], True), "Unigram"),
        (None, set_in(["pre_tokenizer", "replacement"], "_"), "Unigram"),
        (None, set_in(["normalizer"], None), "Unigram"),
        (None, set_in(["added_tokens", 0, "lstrip"], True), "added tokens"),
    ],
)
def test_a_tokenizer_that_cannot_be_split_word_by_word_is_refused_and_leaves_no_file(
    tmp_path, tokenizer, change, reason
):
    make_model(tmp_path, tokenizer)
    if change:
        edit_tokenizer(tmp_path, change)

    with pytest.raises(ValueError, match=reason):
        Encoder(tmp_path)

    assert sorted(path.name for path in tmp_path.iterdir()) == ["model.safetensors", "tokenizer.json"]


def test_a_failed_build_leaves_no_partial_file(tmp_path):
    make_model(tmp_path)
    (tmp_path / "tokenizer.json").write_text('{"model": ')

    with pytest.raises(OperationalError, match="malformed JSON"):
        Encoder(tmp_path)

    assert sorted(path.name for path in tmp_path.iterdir()) == ["model.safetensors", "tokenizer.json"]


@pytest.mark.parametrize(
    "tensors, reason",
    [
        ({"embeddings": np.ones((len(PIECES), 8)), "weights": np.ones(len(PIECES))}, "weights"),
        ({"embeddings": np.ones((len(PIECES), 8), dtype=np.float64)}, "unsupported model2vec tensors"),
        ({"embeddings": np.ones((3, 8), dtype=np.float32)}, "3 rows"),
    ],
)
def test_a_matrix_that_model2vec_would_read_differently_is_refused(tmp_path, tensors, reason):
    make_model(tmp_path, tensors=tensors)

    with pytest.raises(ValueError, match=reason):
        Encoder(tmp_path)


def test_the_text_is_cut_at_the_median_piece_length_of_an_even_vocabulary(tmp_path):
    pieces = [("[PAD]", -6.0), ("[UNK]", -6.0), ("▁", -3.0), ("ab", -1.0), ("abc", -1.0), ("abcd", -1.0)]
    tokenizer, vectors = make_model(tmp_path, unigram(pieces))
    text = "abcd" * 384 + "ab" * 300
    expected = StaticModel(vectors, tokenizer, normalize=True).encode([text])[0]

    assert np.allclose(Encoder(tmp_path).encode(text), expected, atol=1e-6)


def test_many_threads_can_encode_at_once(tmp_path):
    tokenizer, vectors = make_model(tmp_path)
    encoder = Encoder(tmp_path)
    expected = StaticModel(vectors, tokenizer, normalize=True).encode(["pass iae les candidats"])[0]

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda _: encoder.encode("pass iae les candidats"), range(600)))

    assert all(np.allclose(result, expected, atol=1e-6) for result in results)


def test_a_tokenizer_without_added_tokens_is_encoded_as_model2vec_encodes_it(tmp_path):
    tokenizer, vectors = make_model(tmp_path, unigram(added=()))
    expected = StaticModel(vectors, tokenizer, normalize=True).encode(["pass iae"])[0]

    assert np.allclose(Encoder(tmp_path).encode("pass iae"), expected, atol=1e-6)


@pytest.mark.parametrize("content", [b"", b"\x05", b'\x10\x00\x00\x00\x00\x00\x00\x00{"embed'])
def test_a_truncated_matrix_file_is_a_reading_failure_to_retry(tmp_path, content):
    make_model(tmp_path)
    (tmp_path / "model.safetensors").write_bytes(content)

    with pytest.raises(OSError, match="unreadable safetensors header"):
        Encoder(tmp_path)
