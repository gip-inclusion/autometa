"""Finds people's names in a ticket, and whether each is a user, with a fine-tuned CamemBERT: onnxruntime, no torch."""

import re
from pathlib import Path
from typing import Optional

import numpy as np
import onnxruntime
from tokenizers import Encoding, Tokenizer

from .ticket import Found, pieces

# Ranks of a user's and a professional's name in the model's labels: O, USA, PRO, ADR.
USER, PROFESSIONAL = 1, 2
# Why: the model learnt with these words in front of each text; they tell it who writes.
WRITERS = {"requester": "demandeur", "support": "support", "note": "note", "other": "autre"}


def heading(author: str, requester_type: Optional[str]) -> str:
    requester = "candidat" if requester_type == "candidat" else "professionnel" if requester_type else "inconnu"
    return f"{requester} {WRITERS[author]} : "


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

    def find(self, text: str, author: str = "requester", requester_type: Optional[str] = None) -> list[Found]:
        front = heading(author, requester_type)
        return [
            name._replace(start=offset + name.start, end=offset + name.end)
            for offset, piece in pieces(text)
            for name in self.find_in_piece(front, piece)
        ]

    def find_in_piece(self, front: str, text: str) -> list[Found]:
        encoded = self.tokenizer.encode(front + text)
        # Why: 900 characters of digits or emoji can pass the model's 512 tokens; what is cut off is read as well.
        return [name for part in (encoded, *encoded.overflowing) for name in self.find_in_tokens(front, text, part)]

    def find_in_tokens(self, front: str, text: str, encoded: Encoding) -> list[Found]:
        inputs = {
            "input_ids": np.array([encoded.ids], dtype=np.int64),
            "attention_mask": np.array([encoded.attention_mask], dtype=np.int64),
        }
        logits = self.session.run(None, inputs)[0][0]
        odds = np.exp(logits - logits.max(-1, keepdims=True))
        odds /= odds.sum(-1, keepdims=True)
        found: list[Found] = []
        for (start, end), scores in zip(encoded.offsets, odds.tolist()):
            if end <= len(front) or end <= start:
                continue
            start, end = max(start - len(front), 0), end - len(front)
            start += len(re.match(r"\s*", text[start:end])[0])
            user, professional = scores[USER], scores[PROFESSIONAL]
            if start >= end or user + professional < 0.4:
                continue
            start, end = whole_word(text, start, end)
            last = found[-1] if found else None
            joined = last and start - last.end <= 1 and "\n" not in text[last.end : start]
            if last and (start < last.end or (joined and (user > professional) == (last.user > last.professional))):
                user, professional = max(user, last.user), max(professional, last.professional)
                found[-1] = Found(last.start, max(end, last.end), max(user, professional), user, professional)
            else:
                found.append(Found(start, end, max(user, professional), user, professional))
        return [name for name in found if name.user + name.professional >= 0.75]


def whole_word(text: str, start: int, end: int) -> tuple[int, int]:
    """The model reads parts of words; half a name must never stay readable."""
    while start > 0 and text[start - 1].isalpha() and text[start].isalpha():
        start -= 1
    while end < len(text) and text[end].isalpha() and text[end - 1].isalpha():
        end += 1
    return start, end
