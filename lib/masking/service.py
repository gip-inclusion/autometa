"""The one process of a container that holds the name model and masks tickets, one request at a time, over a Unix socket."""

import fcntl
import json
import logging
import os
import signal
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from types import FrameType
from typing import Any, Optional

from .client import READY, REQUEST_SEC, TOO_LONG
from .files import fetch_model
from .lexicons import words
from .names import NameFinder
from .rules import apply, find_users
from .ticket import Found, Requester, Zone

logger = logging.getLogger(__name__)

IDLE_SEC = 600
# Text, author of the zone, type of the requester.
FindNames = Callable[[str, str, Optional[str]], list[Found]]


class TooLong(Exception):
    pass


def mask(ticket: dict) -> dict:
    zones = [Zone(*zone) for zone in ticket["zones"]]
    names = [[Found(*name) for name in found] for found in ticket["names"]]
    spans = find_users(zones, Requester(*ticket["requester"]), names, ticket["staff"])
    return {
        "texts": [apply(zone.text, found) for zone, found in zip(zones, spans, strict=True)],
        "labels": [[span.label for span in found] for found in spans],
    }


def give_up(_signal: int, _frame: Optional[FrameType]) -> None:
    raise TooLong


def work(request: dict, find_names: FindNames) -> dict[str, Any]:
    # Why: the readers wait in line; the pattern matcher too stops at a signal, so no request can hold them for long.
    signal.setitimer(signal.ITIMER_REAL, REQUEST_SEC)
    try:
        return {"done": find_names(*request["piece"]) if "piece" in request else mask(request)}
    except TooLong:
        return {"refused": TOO_LONG}
    except Exception as error:  # noqa: BLE001 # Why: one odd ticket must neither stop the others nor be quoted.
        return {"refused": type(error).__name__}
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


def answer(link: socket.socket, find_names: FindNames) -> None:
    link.settimeout(5)
    request = b""
    while chunk := link.recv(1 << 16):
        request += chunk
    if request:
        link.sendall(json.dumps(work(json.loads(request), find_names)).encode())


def serve(path: Path, find_names: FindNames, ready: Callable[[], None]) -> None:
    signal.signal(signal.SIGALRM, give_up)
    path.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen(1024)
        listener.settimeout(IDLE_SEC)
        ready()
        while True:
            try:
                link, _ = listener.accept()
            except TimeoutError:
                return
            with link:
                try:
                    # Why: the readers in line see by this date that it is at work, and do not take it for stuck.
                    os.utime(path.with_suffix(".lock"))
                    answer(link, find_names)
                except (OSError, ValueError) as error:
                    logger.debug("Reader left before its answer: %s", type(error).__name__)


def tell_ready() -> None:
    """Tells the reader that started this process, then says nothing more: from now on it reads tickets."""
    try:
        os.write(sys.stdout.fileno(), READY + b"\n")
    except BrokenPipeError:
        logger.debug("The reader that started this process is gone")
    with Path(os.devnull).open("w") as nowhere:
        os.dup2(nowhere.fileno(), sys.stdout.fileno())
        os.dup2(nowhere.fileno(), sys.stderr.fileno())


def main() -> None:
    path = Path(sys.argv[1])
    with path.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            tell_ready()
            return
        lock.truncate(0)
        lock.write(str(os.getpid()))
        lock.flush()
        # Why: read before the first ticket, a missing list is a failure to start, which is told, not a refused ticket.
        words()
        serve(path, NameFinder(fetch_model()).find, tell_ready)


if __name__ == "__main__":
    main()
