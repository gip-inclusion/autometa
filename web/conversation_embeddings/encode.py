"""Encode a text like model2vec's StaticModel without loading the model: pieces in SQLite, rows read from the file."""

import json
import os
import re
import struct
from pathlib import Path

import numpy as np
from sqlalchemy import create_engine, text
from tokenizers import Tokenizer

# model2vec's default for `StaticModel.encode`: tokens past this many are dropped.
MAX_TOKENS = 512
# Why: few pieces are longer (1,215 of potion-multilingual's 500,353); kept in memory, they spare looking up every
# substring of up to 186 characters.
SHORT = 16
SPACE = "▁"


def build_pieces(folder: Path) -> Path:
    """Write the tokenizer's pieces and scores to SQLite once per model folder, parsed by SQLite rather than Python."""
    path = folder / "pieces.sqlite"
    if path.exists():
        return path
    partial = path.with_name(f"{path.name}.{os.getpid()}")
    partial.unlink(missing_ok=True)
    # Why: written straight to the file, the build leaves no memory behind in the process that serves requests.
    engine = create_engine(f"sqlite:///{partial}")
    try:
        with engine.begin() as db:
            db.execute(
                text("create table source as select cast(:spec as text) as spec"),
                {"spec": (folder / "tokenizer.json").read_bytes()},
            )
            kind, unknown, fallback, replacement, spanning = db.execute(
                text(
                    "select spec ->> '$.model.type', spec ->> '$.model.unk_id', spec ->> '$.model.byte_fallback', "
                    "spec ->> '$.pre_tokenizer.replacement', (select count(*) from json_each(spec, '$.model.vocab') "
                    "where instr(substr(value ->> 0, 2), :space)) from source"
                ),
                {"space": SPACE},
            ).one()
            if kind != "Unigram" or unknown is None or fallback or replacement != SPACE:
                raise ValueError(f"unsupported tokenizer: {kind}")
            # Why: splitting word by word gives the tokenizer's own pieces only when no piece spans a space.
            if spanning:
                raise ValueError(f"unsupported tokenizer: {spanning} pieces span a space")
            db.execute(text("create table pieces (piece text primary key, id integer, score real) without rowid"))
            db.execute(
                text(
                    "insert into pieces select value ->> 0, key, value ->> 1 "
                    "from json_each((select spec from source), '$.model.vocab')"
                )
            )
            count, lowest = db.execute(text("select count(*), min(score) from pieces")).one()
            middle = db.scalars(
                text("select length(piece) from pieces order by length(piece) limit :size offset :skip"),
                {"size": 2 - count % 2, "skip": (count - 1) // 2},
            ).all()
            long = db.execute(
                text("select piece, id, score from pieces where length(piece) > :short"), {"short": SHORT}
            )
            rules = db.scalar(
                text(
                    "select json_set(spec, '$.model.vocab', (select json_group_array(json(value)) "
                    "from json_each((select spec from source), '$.model.vocab') where key <= :unknown)) from source"
                ),
                {"unknown": unknown},
            )
            meta = {
                "rules": rules,
                "median": int(sum(middle) / len(middle)),
                # tokenizers scores a character no piece covers 10 below the lowest piece (`K_UNK_PENALTY`).
                "unknown": [unknown, lowest - 10.0],
                "long": [list(row) for row in long],
            }
            db.execute(text("drop table source"))
            db.execute(text("create table meta (key text primary key, value text)"))
            db.execute(
                text("insert into meta values (:key, :value)"),
                [{"key": key, "value": json.dumps(value)} for key, value in meta.items()],
            )
    except ValueError:
        partial.unlink()
        raise
    finally:
        engine.dispose()
    partial.replace(path)
    return path


def rows_location(path: Path) -> tuple[int, int]:
    """Where the embedding matrix starts in its safetensors file, and how many floats a row holds."""
    with path.open("rb") as file:
        size = struct.unpack("<Q", file.read(8))[0]
        header = json.loads(file.read(size))
    tensors = {name: tensor for name, tensor in header.items() if name != "__metadata__"}
    # Why: weights or a token mapping change how model2vec averages the rows; this encoder only reproduces a bare matrix.
    if set(tensors) != {"embeddings"} or tensors["embeddings"]["dtype"] != "F32":
        raise ValueError(f"unsupported model2vec tensors: {sorted(tensors)}")
    return 8 + size + tensors["embeddings"]["data_offsets"][0], tensors["embeddings"]["shape"][1]


class Encoder:
    """One model's pieces looked up in SQLite and its rows read from disk, each call holding only what it uses."""

    def __init__(self, folder: Path):
        self.pieces = create_engine(f"sqlite:///file:{build_pieces(folder)}?mode=ro&uri=true")
        self.matrix = folder / "model.safetensors"
        self.offset, self.width = rows_location(self.matrix)
        with self.pieces.connect() as db:
            meta = {key: json.loads(value) for key, value in db.execute(text("select key, value from meta"))}
        self.rules = Tokenizer.from_str(meta["rules"])
        self.cut = MAX_TOKENS * meta["median"]
        self.unknown_id, self.unknown_score = meta["unknown"]
        self.long = {piece: (token, score) for piece, token, score in meta["long"]}

    def encode(self, sentence: str) -> list[float]:
        """The normalized mean of the text's token rows, cut as model2vec does."""
        ids = self.tokens(sentence)[:MAX_TOKENS]
        if not ids:
            return [0.0] * self.width
        size = self.width * 4
        with self.matrix.open("rb") as file:
            rows = [np.frombuffer(os.pread(file.fileno(), size, self.offset + n * size), dtype="<f4") for n in ids]
        mean = np.mean(rows, axis=0)
        return (mean / (np.linalg.norm(mean) + 1e-32)).tolist()

    def tokens(self, sentence: str) -> list[int]:
        """The ids of the pieces tokenizers would give for the start of the text model2vec keeps."""
        normalized = self.rules.normalizer.normalize_str(sentence[: self.cut])
        spaced = "".join(part for part, _ in self.rules.pre_tokenizer.pre_tokenize_str(normalized))
        words = re.findall(f"{SPACE}[^{SPACE}]*|[^{SPACE}]+", spaced)
        known = self.lookup({
            word[start:end]
            for word in words
            for start in range(len(word))
            for end in range(start + 1, min(len(word), start + SHORT) + 1)
        })
        return [token for word in words for token in self.split(word, known)]

    def lookup(self, candidates: set[str]) -> dict[str, tuple[int, float]]:
        """The id and score of each candidate that is one of the tokenizer's pieces."""
        with self.pieces.connect() as db:
            rows = db.execute(
                text("select piece, id, score from pieces where piece in (select value from json_each(:candidates))"),
                {"candidates": json.dumps(list(candidates))},
            )
            return {piece: (token, score) for piece, token, score in rows}

    def split(self, word: str, known: dict[str, tuple[int, float]]) -> list[int]:
        """The most probable split of a word into pieces, with the ties and unknown rules of tokenizers' Unigram."""
        long = {}
        for piece, (token, score) in self.long.items() if len(word) > SHORT else ():
            start = word.find(piece)
            while start != -1:
                long.setdefault(start, []).append((start + len(piece), token, score))
                start = word.find(piece, start + 1)
        best: list[tuple[float, int, int] | None] = [(0.0, 0, 0)] + [None] * len(word)
        for start in range(len(word)):
            reached = best[start][0]
            ends = range(start + 1, min(len(word), start + SHORT) + 1)
            candidates = [(end, *known[word[start:end]]) for end in ends if word[start:end] in known]
            candidates += sorted(long.get(start, []))
            if not candidates or candidates[0][0] != start + 1:
                candidates.append((start + 1, self.unknown_id, self.unknown_score))
            for end, token, score in candidates:
                if best[end] is None or reached + score > best[end][0]:
                    best[end] = (reached + score, start, token)
        ids, end = [], len(word)
        while end > 0:
            _, start, token = best[end]
            if not (token == self.unknown_id and ids and ids[-1] == self.unknown_id):
                ids.append(token)
            end = start
        return ids[::-1]
