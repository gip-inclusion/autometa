"""Finds people's names in French text with CamemBERT, quantised: onnxruntime only, no torch."""

import re
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import onnxruntime
from tokenizers import Encoding, Tokenizer

from .ticket import Found

# Rank of « I-PER » in the model's labels: O, I-LOC, I-PER, I-MISC, I-ORG.
PERSON = 2


def pieces(text: str, size: int = 900) -> Iterator[tuple[int, str]]:
    """Cuts at line ends, else at spaces, and keeps each piece's position."""
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            cut = text.rfind("\n", start + 200, end)
            if cut < 0:
                cut = text.rfind(" ", start + 200, end)
            if cut > 0:
                end = cut + 1
        if text[start:end].strip():
            yield start, text[start:end]
        start = end


class NameFinder:
    def __init__(self, folder: Path) -> None:
        options = onnxruntime.SessionOptions()
        # Why: two threads leave the rest of the container's processors to the conversations.
        options.intra_op_num_threads = 2
        # Why: by default idle threads spin, which takes CPU from the conversations between two tickets.
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.session = onnxruntime.InferenceSession(folder / "model.onnx", options, providers=["CPUExecutionProvider"])
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.enable_truncation(512)

    def find(self, text: str) -> list[Found]:
        return [
            Found(offset + found.start, offset + found.end, found.score)
            for offset, piece in pieces(text)
            for found in self.find_in_piece(piece)
        ]

    def find_in_piece(self, text: str) -> list[Found]:
        encoded = self.tokenizer.encode(text)
        # Why: 900 characters of digits or emoji can pass the model's 512 tokens; what is cut off is read as well.
        return [name for part in (encoded, *encoded.overflowing) for name in self.find_in_tokens(text, part)]

    def find_in_tokens(self, text: str, encoded: Encoding) -> list[Found]:
        inputs = {
            "input_ids": np.array([encoded.ids], dtype=np.int64),
            "attention_mask": np.array([encoded.attention_mask], dtype=np.int64),
        }
        logits = self.session.run(None, inputs)[0][0]
        odds = np.exp(logits - logits.max(-1, keepdims=True))
        found: list[Found] = []
        for (start, end), score in zip(encoded.offsets, (odds / odds.sum(-1, keepdims=True))[:, PERSON].tolist()):
            if end <= start or score < 0.3:
                continue
            start += len(re.match(r"\s*", text[start:end])[0])
            last = found[-1] if found else None
            if last and start - last.end <= 1 and "\n" not in text[last.end : start]:
                found[-1] = Found(last.start, end, max(last.score, score))
            else:
                found.append(Found(start, end, score))
        return found
