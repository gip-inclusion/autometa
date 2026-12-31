"""The one process of a container that holds the name model and masks tickets, one at a time, over a Unix socket."""

import fcntl
import json
import logging
import os
import re
import signal
import socket
import sys
from collections.abc import Callable
from pathlib import Path

from .client import STARTED, socket_path
from .files import fetch_model
from .lexicons import fold, words
from .rules import apply, find_users
from .ticket import Found, Requester, Zone

logger = logging.getLogger(__name__)

IDLE_SEC = 600
# Why: the largest tickets take a few seconds; past this, a pattern or the model is stuck.
TICKET_SEC = 25
FILE_WORDS = frozenset("cv pass iae nir siret siae img image images scan screenshot capture pdf doc whatsapp".split())


def hide_file_name(name: str) -> str:
    """Hides a file name that still holds a word French does not know: it may name someone the ticket does not."""
    stem, dot, extension = name.rpartition(".")
    left = re.findall(r"[^\W\d_]{2,}", re.sub(r"\[USAGER [^\]]*\]", " ", stem or extension))
    if all(fold(word) in words() or fold(word) in FILE_WORDS for word in left):
        return name
    return f"[USAGER ? · nom de fichier]{dot}{extension if stem else ''}"


def mask(ticket: dict, find_names: Callable[[str], list[Found]]) -> dict:
    zones = [Zone(*zone) for zone in ticket["zones"]]
    names = [find_names(zone.text) if zone.reads_names and zone.text.strip() else [] for zone in zones]
    spans = find_users(zones, Requester(*ticket["requester"]), names, ticket["staff"])
    texts = [apply(zone.text, found) for zone, found in zip(zones, spans, strict=True)]
    return {
        "texts": [
            hide_file_name(text) if zone.kind == "attachment" else text for zone, text in zip(zones, texts, strict=True)
        ],
        "labels": [[span.label for span in found] for found in spans],
    }


def read_all(link: socket.socket) -> bytes:
    request = b""
    while chunk := link.recv(1 << 16):
        request += chunk
    return request


def answer(link: socket.socket, find_names: Callable[[str], list[Found]]) -> None:
    link.settimeout(5)
    request = read_all(link)
    if not request:
        return
    link.sendall(STARTED)
    # Why: an error here ends the process rather than being caught: the reader sees its answer stop after STARTED and
    # refuses its ticket, the others ask a new process, and nothing that quotes the ticket goes anywhere.
    link.sendall(json.dumps(mask(json.loads(request), find_names)).encode())


def serve(path: Path, find_names: Callable[[str], list[Found]], ready: Callable[[], None]) -> None:
    # Why: SIGALRM's default action ends the process even inside a regular expression that never returns, where no
    # Python code would run any more. Set again here, as the process that started this one may have ignored it.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    path.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen(128)
        listener.settimeout(IDLE_SEC)
        ready()
        while True:
            try:
                link, _ = listener.accept()
            except TimeoutError:
                return
            with link:
                signal.setitimer(signal.ITIMER_REAL, TICKET_SEC)
                try:
                    answer(link, find_names)
                except OSError as error:
                    logger.debug("Reader left before its answer: %s", type(error).__name__)
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)


def tell_ready() -> None:
    """Tells the reader that started this process, then lets go of its pipe."""
    try:
        os.write(sys.stdout.fileno(), STARTED)
    except BrokenPipeError:
        logger.debug("The reader that started this process is gone")
    with Path(os.devnull).open("w") as nowhere:
        os.dup2(nowhere.fileno(), sys.stdout.fileno())


def main() -> None:
    # Why: detached from the agent that started it, or its end and the memory guard would take this process with it.
    if os.fork():
        os._exit(0)
    path = socket_path()
    with path.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            tell_ready()
            return
        # Why: loaded after the fork, which the threads these libraries start would not survive.
        from .names import NameFinder

        serve(path, NameFinder(fetch_model()).find, tell_ready)


if __name__ == "__main__":
    main()
