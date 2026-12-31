"""Why masking is down in this container: kept for the sources page, and told once to the team."""

import fcntl
import logging
import os
import time
from pathlib import Path

from web import alerts, config

logger = logging.getLogger(__name__)


class MaskingUnavailable(Exception):
    """No masked ticket could be produced; its message says why and never holds any text of a ticket."""


def run_dir() -> Path:
    return config.WORKDIR_ROOT / f"autometa-masking-{os.getuid()}"


def private_run_dir() -> Path:
    """The folder of the socket and of the last failure, open to this system user only."""
    folder = run_dir()
    folder.mkdir(mode=0o700, exist_ok=True)
    status = folder.lstat()
    if status.st_uid != os.getuid() or status.st_mode & 0o077:
        raise MaskingUnavailable(f"{folder} is open to other users")
    return folder


def is_news(cause: str) -> bool:
    """True once a day for a given cause, however many readers meet it."""
    with (private_run_dir() / "told").open("a+") as told:
        fcntl.flock(told, fcntl.LOCK_EX)
        told.seek(0)
        if told.read() == cause and time.time() - os.fstat(told.fileno()).st_mtime < 86400:
            return False
        told.truncate(0)
        told.write(cause)
        return True


def record(cause: str) -> None:
    try:
        (private_run_dir() / "cause").write_text(cause)
        news = is_news(cause)
    except (OSError, MaskingUnavailable) as error:
        logger.warning("Masking is down and its cause cannot be kept: %s", type(error).__name__)
        return
    if news:
        alerts.notify_alert_channel(
            ":red_circle: *Masquage des usagers en panne* : aucun texte de ticket Zendesk n'est transmis tant que "
            f"cela dure. Cause : `{cause}`"
        )


def last_cause() -> str:
    """Why the last ticket was withheld; empty when masking works or was not asked yet."""
    try:
        return (run_dir() / "cause").read_text()
    except OSError:
        return ""


def clear() -> None:
    if last_cause():
        (run_dir() / "cause").unlink(missing_ok=True)
