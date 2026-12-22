"""Prepare the message embedding model and embed search queries without loading the model in memory."""

import logging
import time
from pathlib import Path
from threading import Event

import httpx
from huggingface_hub import snapshot_download
from sqlalchemy.exc import SQLAlchemyError

from web import alerts, config
from web.conversation_embeddings.encode import Encoder
from web.conversation_embeddings.generate_conversation_embeddings import normalize_embedding

logger = logging.getLogger(__name__)

_encoder: Encoder | None = None
_MODEL_RETRY_DELAYS = (60, 60)


def prepare_embedding_model(stop_event: Event) -> None:
    """Fetch the model's files with bounded retries, then write its pieces to disk; nothing stays in memory."""
    global _encoder
    if _encoder is not None:
        return

    started = time.perf_counter()
    logger.info("Preparing embedding model: %s", config.EMBEDDING_MODEL)
    max_attempts = len(_MODEL_RETRY_DELAYS) + 1
    for attempt in range(1, max_attempts + 1):
        if stop_event.is_set():
            return
        try:
            folder = snapshot_download(
                config.EMBEDDING_MODEL,
                revision=config.EMBEDDING_MODEL_REVISION,
                allow_patterns=["tokenizer.json", "model.safetensors"],
            )
            _encoder = Encoder(Path(folder))
        except ValueError as refusal:
            logger.exception("Embedding model %s cannot be encoded from disk", config.EMBEDDING_MODEL)
            alerts.notify_alert_channel(
                f"Suggestions de conversations similaires coupées : le modèle {config.EMBEDDING_MODEL} "
                f"ne peut pas être lu depuis le disque ({refusal})."
            )
            return
        except OSError, httpx.HTTPError, SQLAlchemyError:
            # Why: this optional background task must not interrupt the app if model preparation fails.
            if attempt == max_attempts:
                logger.exception("Embedding model preparation failed after %d attempts", attempt)
                return
            delay = _MODEL_RETRY_DELAYS[attempt - 1]
            logger.warning(
                "Embedding model preparation attempt %d/%d failed; retrying in %d seconds",
                attempt,
                max_attempts,
                delay,
                exc_info=True,
            )
            if stop_event.wait(delay):
                return
            continue
        logger.info("Embedding model ready in %.2f seconds after %d attempt(s)", time.perf_counter() - started, attempt)
        return


def is_embedding_model_ready() -> bool:
    """Return whether the model's files and pieces are on disk, ready to embed queries."""
    return _encoder is not None


def embed_query(query: str) -> list[float]:
    """Embed a query from the model's files on disk and normalize the resulting vector."""
    return normalize_embedding(_encoder.encode(query))
