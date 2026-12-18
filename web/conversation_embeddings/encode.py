"""Encode a text like model2vec's StaticModel without loading the model: pieces in SQLite, rows read from the file."""

import json
import os
import re
import sqlite3
import struct
from pathlib import Path

import numpy as np
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool
from tokenizers import Tokenizer

# model2vec's default for `StaticModel.encode`: tokens past this many are dropped.
MAX_TOKENS = 512
# Why: few pieces are longer (1,215 of potion-multilingual's 500,353); kept in memory, they spare looking up every
# substring of up to 186 characters.
SHORT = 16
SPACE = "▁"


def build_pieces(folder: Path) -> Path:
    """Write the tokenizer's pieces and scores to SQLite once per model folder, parsed by SQLite rather than Python."""
    # Why: a file written with another SHORT would miss pieces without failing, so SHORT names the file.
    path = folder / f"pieces-{SHORT}.sqlite"
    if path.exists():
        return path
    partial = path.with_name(f"{path.name}.{os.getpid()}")
    partial.unlink(missing_ok=True)
    # Why: written straight to the file rather than built in memory, the build leaves almost nothing in the process
    # that serves requests (measured on Linux).
    engine = create_engine(f"sqlite:///{partial}")
    try:
        with engine.begin() as db:
            db.execute(
                text("create table source as select cast(:spec as text) as spec"),
                {"spec": (folder / "tokenizer.json").read_bytes()},
            )
            kind, unknown, fallback, replacement, no_normalizer, spanning, unusual = db.execute(
                text(
                    "select spec ->> '$.model.type', spec ->> '$.model.unk_id', spec ->> '$.model.byte_fallback', "
                    "spec ->> '$.pre_tokenizer.replacement', spec ->> '$.normalizer' is null, "
                    "(select count(*) from json_each(spec, '$.model.vocab') where instr(substr(value ->> 0, 2), :space)), "
                    "(select count(*) from json_each(spec, '$.added_tokens') where value ->> 'normalized' "
                    "or value ->> 'lstrip' or value ->> 'rstrip' or value ->> 'single_word') from source"
                ),
                {"space": SPACE},
            ).one()
            if kind != "Unigram" or unknown is None or fallback or replacement != SPACE or no_normalizer:
                raise ValueError(f"unsupported tokenizer: {kind}")
            # Why: splitting word by word gives the tokenizer's own pieces only when no piece spans a space.
            if spanning:
                raise ValueError(f"unsupported tokenizer: {spanning} pieces span a space")
            if unusual:
                raise ValueError(f"unsupported tokenizer: {unusual} added tokens are matched other than verbatim")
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
            ).all()
            added = db.execute(
                text(
                    "select value ->> 'content', value ->> 'id' "
                    "from json_each((select spec from source), '$.added_tokens')"
                )
            ).all()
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
                "added": dict(added),
                "count": count,
            }
            db.execute(text("drop table source"))
            db.execute(text("create table meta (key text primary key, value text)"))
            db.execute(
                text("insert into meta values (:key, :value)"),
                [{"key": key, "value": json.dumps(value)} for key, value in meta.items()],
            )
        partial.replace(path)
    finally:
        engine.dispose()
        partial.unlink(missing_ok=True)
    return path


def rows_location(path: Path) -> tuple[int, int, int]:
    """Where the embedding matrix starts in its safetensors file, its number of rows and of floats per row."""
    try:
        with path.open("rb") as file:
            size = struct.unpack("<Q", file.read(8))[0]
            header = json.loads(file.read(size))
    except (struct.error, ValueError) as error:
        # Why: a truncated or half-downloaded file is a reading failure worth retrying, not a refused format.
        raise OSError(f"unreadable safetensors header in {path}: {error}") from error
    tensors = {name: tensor for name, tensor in header.items() if name != "__metadata__"}
    # Why: weights or a token mapping change how model2vec averages the rows; this encoder only reproduces a bare matrix.
    if set(tensors) != {"embeddings"} or tensors["embeddings"]["dtype"] != "F32":
        raise ValueError(f"unsupported model2vec tensors: {sorted(tensors)}")
    rows, width = tensors["embeddings"]["shape"]
    return 8 + size + tensors["embeddings"]["data_offsets"][0], rows, width


class Encoder:
    """One model's pieces looked up in SQLite and its rows read from disk, each call holding only what it uses."""

    def __init__(self, folder: Path):
        pieces = build_pieces(folder).as_uri()
        # Why: with a `creator`, SQLAlchemy takes the engine for an in-memory database and shares 5 connections between
        # threads, closing one that another thread is still reading: SQLite then crashes the process.
        self.pieces = create_engine(
            "sqlite://",
            creator=lambda: sqlite3.connect(f"{pieces}?mode=ro", uri=True, check_same_thread=False),
            poolclass=NullPool,
        )
        self.matrix = folder / "model.safetensors"
        self.offset, rows, self.width = rows_location(self.matrix)
        with self.pieces.connect() as db:
            meta = {key: json.loads(value) for key, value in db.execute(text("select key, value from meta"))}
        if rows < max([meta["count"], *(token + 1 for token in meta["added"].values())]):
            raise ValueError(f"the matrix has {rows} rows for {meta['count']} pieces")
        self.rules = Tokenizer.from_str(meta["rules"])
        self.cut = MAX_TOKENS * meta["median"]
        self.unknown_id, self.unknown_score = meta["unknown"]
        self.long = {piece: (token, score) for piece, token, score in meta["long"]}
        self.added = meta["added"]
        longest_first = sorted(self.added, key=len, reverse=True)
        self.added_pattern = re.compile("|".join(map(re.escape, longest_first))) if self.added else None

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
        """The ids tokenizers would give for the start of the text model2vec keeps, up to model2vec's token limit."""
        cut = sentence[: self.cut]
        units: list[int | str] = []
        start = 0
        if self.added_pattern:
            for found in self.added_pattern.finditer(cut):
                units += [*self.words(cut[start : found.start()]), self.added[found.group()]]
                start = found.end()
        # Why: each word or added token gives at least one token, so the units past the limit are never needed.
        units = [*units, *self.words(cut[start:])][:MAX_TOKENS]
        words = [unit for unit in units if isinstance(unit, str)]
        known = self.lookup({
            word[begin:end]
            for word in words
            for begin in range(len(word))
            for end in range(begin + 1, min(len(word), begin + SHORT) + 1)
        })
        return [token for unit in units for token in ([unit] if isinstance(unit, int) else self.split(unit, known))]

    def words(self, part: str) -> list[str]:
        """The words of a part of the text as tokenizers' normalizer and pre-tokenizer leave them."""
        normalized = self.rules.normalizer.normalize_str(part)
        spaced = "".join(piece for piece, _ in self.rules.pre_tokenizer.pre_tokenize_str(normalized))
        return re.findall(f"{SPACE}[^{SPACE}]*|[^{SPACE}]+", spaced)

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
        if len(word) > SHORT:
            for piece, hit in self.long.items():
                start = word.find(piece)
                while start != -1:
                    long.setdefault(start, []).append((start + len(piece), *hit))
                    start = word.find(piece, start + 1)
        best: list[tuple[float, int, int] | None] = [(0.0, 0, 0)] + [None] * len(word)
        for start in range(len(word)):
            reached = best[start][0]
            ends = range(start + 1, min(len(word), start + SHORT) + 1)
            candidates = [(end, *known[word[start:end]]) for end in ends if word[start:end] in known]
            candidates += long.get(start, [])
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
