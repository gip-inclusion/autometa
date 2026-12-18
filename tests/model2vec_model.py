"""A tiny model2vec model on disk, its tokenizer shaped like potion-multilingual's."""

import json

import numpy as np
from safetensors.numpy import save_file
from tokenizers import Tokenizer, normalizers, pre_tokenizers
from tokenizers.models import Unigram

PIECES = [
    ("[PAD]", -6.0),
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
    ("zq", -20.0),
    ("uv", -1.0),
    ("u", -12.0),
    ("vw", -12.0),
    ("▁insertionprofessionnelle", -2.0),
    ("professionnellement", -2.0),
    ("ment", -3.0),
]


def unigram(pieces=PIECES, added=("[PAD]", "[UNK]")):
    """A Unigram tokenizer with Metaspace pre-tokenization and two special added tokens, as in potion-multilingual."""
    tokenizer = Tokenizer(Unigram(pieces, unk_id=1, byte_fallback=False))
    tokenizer.normalizer = normalizers.Sequence([normalizers.NFKC(), normalizers.Replace("-", " - ")])
    tokenizer.pre_tokenizer = pre_tokenizers.Metaspace(replacement="▁", prepend_scheme="always", split=False)
    tokenizer.add_special_tokens(list(added))
    return tokenizer


def make_model(folder, tokenizer=None, tensors=None):
    """Write a tokenizer and a random matrix where model2vec expects them."""
    tokenizer = tokenizer or unigram()
    tokenizer.save(str(folder / "tokenizer.json"))
    vectors = np.random.default_rng(3).normal(size=(tokenizer.get_vocab_size(), 8)).astype(np.float32)
    save_file(tensors or {"embeddings": vectors}, str(folder / "model.safetensors"))
    return tokenizer, vectors


def edit_tokenizer(folder, change):
    """Rewrite the tokenizer file on disk through a function of its JSON."""
    spec = json.loads((folder / "tokenizer.json").read_text())
    change(spec)
    (folder / "tokenizer.json").write_text(json.dumps(spec))
