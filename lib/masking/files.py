"""The name model's files: their origin, their pinned hash and their download from our bucket."""

import hashlib
import logging
import os
import time
from pathlib import Path
from threading import Event
from typing import Optional

from botocore.exceptions import BotoCoreError

from web import config, s3

from . import outage

logger = logging.getLogger(__name__)

# Built by scripts/build_masking_model.py from Jean-Baptiste/camembert-ner (MIT) at a pinned revision.
FILES = {
    "model.onnx": "35509ef89eca109c1f541ebfeed22701011ed854222959659490be8540adfe7e",
    "tokenizer.json": "9ba012bda95411a9a6509be2d55ca53b36ba82f47ec34ca634a2649a4d385662",  # gitleaks:allow
}
# Why: the hash names the folder, so a new model never replaces the one a running container still expects.
FOLDER = f"camembert-ner-{FILES['model.onnx'][:12]}"


class ModelMissing(Exception):
    """The model's files are neither on disk nor in the bucket, or are not the expected ones."""


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def is_present() -> bool:
    return all((config.MODELS_DIR / FOLDER / name).exists() for name in FILES)


def download(name: str, path: Path, stop: Optional[Event]) -> None:
    """Gives up when asked to stop, or after five minutes of a bucket that answers too slowly."""
    deadline = time.monotonic() + 300
    try:
        chunks = s3.models.stream(f"{FOLDER}/{name}")
        if chunks is None:
            raise ModelMissing(f"{name} is not in the bucket")
        with path.open("wb") as file:
            for chunk in chunks:
                if (stop and stop.is_set()) or time.monotonic() > deadline:
                    raise ModelMissing(f"the download of {name} was interrupted")
                file.write(chunk)
    except BotoCoreError as error:
        raise ModelMissing(f"{name} could not be downloaded") from error


def fetch_model(stop: Optional[Event] = None) -> Path:
    """The model's folder, its files downloaded from our bucket when missing and checked against their pinned hash."""
    folder = config.MODELS_DIR / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        path = folder / name
        if path.exists() and sha256(path) == expected:
            continue
        if not config.S3_BUCKET:
            raise ModelMissing(f"{name} is absent and no bucket is configured")
        partial = path.with_name(f"{name}.{os.getpid()}")
        try:
            download(name, partial, stop)
            if sha256(partial) != expected:
                raise ModelMissing(f"{name} does not have the pinned hash")
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)
        logger.info("Masking model file %s downloaded", name)
    return folder


def prefetch(stop: Event) -> None:
    """Downloads the model when the application starts, so that no conversation waits for it."""
    try:
        fetch_model(stop)
    except (ModelMissing, OSError) as error:
        if stop.is_set():
            return
        # Why: only Zendesk tickets need it; the rest of the application starts without.
        logger.exception("Masking model absent: Zendesk tickets will be withheld")
        outage.record(f"{type(error).__name__}: {error}")
