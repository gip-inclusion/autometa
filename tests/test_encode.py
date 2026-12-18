"""Encodage d'un texte depuis les fichiers du modèle, à l'identique de model2vec."""

import numpy as np
import pytest
from model2vec import StaticModel
from safetensors.numpy import save_file
from tokenizers import Tokenizer, normalizers, pre_tokenizers
from tokenizers.models import Unigram, WordLevel

from web.conversation_embeddings.encode import Encoder, build_pieces

PIECES = [
    ("[UNK]", -6.0),
    ("▁", -3.0),
    ("▁pass", -2.0),
    ("▁iae", -2.0),
    ("▁les", -2.0),
    ("▁candidat", -3.0),
    ("s", -2.5),
    ("▁c", -4.0),
    ("a", -4.5),
    ("n", -4.5),
    ("d", -4.5),
    ("i", -4.5),
    ("t", -4.5),
    ("▁-", -2.5),
    ("▁Saint", -3.0),
    ("▁De", -3.5),
    ("nis", -3.5),
    ("De", -4.0),
    ("x", -1.0),
    ("xx", -2.0),
    ("xxx", -3.0),
    ("▁insertionprofessionnelle", -2.0),
    ("professionnellement", -2.0),
    ("ment", -3.0),
]


def make_model(folder, tokenizer=None, tensors=None):
    """A tiny model2vec model on disk, its tokenizer built like potion-multilingual's."""
    if tokenizer is None:
        tokenizer = Tokenizer(Unigram(PIECES, unk_id=0, byte_fallback=False))
        tokenizer.normalizer = normalizers.Sequence([normalizers.NFKC(), normalizers.Replace("-", " - ")])
        tokenizer.pre_tokenizer = pre_tokenizers.Metaspace(replacement="▁", prepend_scheme="always", split=False)
    tokenizer.save(str(folder / "tokenizer.json"))
    vectors = np.random.default_rng(3).normal(size=(tokenizer.get_vocab_size(), 8)).astype(np.float32)
    save_file(tensors or {"embeddings": vectors}, str(folder / "model.safetensors"))
    return tokenizer, vectors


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
        "pass " * 900,
        "pass " * 300 + "iae " * 300,
        "a " * 300 + "iae " * 300,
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
        "candidat 日本語 xxxxx",
        "Saint-Denis De nis",
        "insertionprofessionnelle",
        "insertionprofessionnellement",
        "x" * 40 + "professionnellementprofessionnellement",
    ],
)
def test_tied_splits_and_unknown_characters_give_the_tokenizer_s_own_pieces_in_order(tmp_path, text):
    tokenizer, _ = make_model(tmp_path)

    assert Encoder(tmp_path).tokens(text) == tokenizer.encode(text, add_special_tokens=False).ids


def test_the_pieces_are_written_once_per_model_folder(tmp_path):
    make_model(tmp_path)
    written = build_pieces(tmp_path).stat().st_mtime_ns

    Encoder(tmp_path)

    assert (tmp_path / "pieces.sqlite").stat().st_mtime_ns == written


def word_level():
    """A tokenizer that maps whole words, not Unigram pieces."""
    tokenizer = Tokenizer(WordLevel({"[UNK]": 0, "pass": 1}, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
    return tokenizer


def spanning_pieces():
    """A Unigram tokenizer with a piece that crosses a space."""
    tokenizer = Tokenizer(Unigram([*PIECES, ("▁pass▁iae", -1.0)], unk_id=0, byte_fallback=False))
    tokenizer.pre_tokenizer = pre_tokenizers.Metaspace(replacement="▁", prepend_scheme="always", split=False)
    return tokenizer


@pytest.mark.parametrize("tokenizer, reason", [(word_level(), "WordLevel"), (spanning_pieces(), "span a space")])
def test_a_tokenizer_that_cannot_be_split_word_by_word_is_refused(tmp_path, tokenizer, reason):
    make_model(tmp_path, tokenizer)

    with pytest.raises(ValueError, match=reason):
        Encoder(tmp_path)

    assert not (tmp_path / "pieces.sqlite").exists()


def test_a_model_with_weights_is_refused_rather_than_encoded_differently(tmp_path):
    vectors = np.ones((len(PIECES), 8), dtype=np.float32)
    make_model(tmp_path, tensors={"embeddings": vectors, "weights": np.ones(len(PIECES), dtype=np.float32)})

    with pytest.raises(ValueError, match="weights"):
        Encoder(tmp_path)
