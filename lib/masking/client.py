"""Has a ticket masked by the container's masking process, started on demand and shared by every reader."""

import fcntl
import functools
import hashlib
import json
import os
import select
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, NamedTuple, Optional

from web import config

from . import outage
from .outage import MaskingUnavailable
from .ticket import Found, Requester, Zone, pieces

# Why: an agent's command is cut at 120 s; the refusal must come well before, with its reason.
PATIENCE_SEC = 60
# What the process allows itself for one request.
REQUEST_SEC = 15
READY = b"ready"
TOO_LONG = "trop long"


class TicketNotMasked(MaskingUnavailable):
    """Masking works, but not on this ticket: asking again would change nothing."""


class OutOfTime(TicketNotMasked):
    """The time ran out while the process was at work, on this ticket or on those before it: a later try may pass."""

    def __init__(self) -> None:
        super().__init__("le temps a manqué")


class MaskedTicket(NamedTuple):
    texts: list[str]
    labels: list[list[str]]


@functools.cache
def version() -> str:
    """Of this package: a process started by older code is never asked."""
    sources = sorted(Path(__file__).parent.glob("*.py"))
    return hashlib.sha256(b"".join(source.read_bytes() for source in sources)).hexdigest()[:12]


def socket_path() -> Path:
    return outage.run_dir() / f"{version()}.sock"


def process_id(path: Optional[Path] = None) -> Optional[int]:
    """The masking process, which holds its lock from its start to its end; None when there is none."""
    try:
        with (path or socket_path()).with_suffix(".lock").open() as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                written = lock.read()
                return int(written) if written.isdigit() else 0
    except OSError:
        return None
    return None


def stop_if_stuck(path: Path, asked: float) -> bool:
    """Ends a process that has taken no request for longer than it allows itself for one, so that another can start."""
    lock = path.with_suffix(".lock")
    limit = REQUEST_SEC + 5
    if time.monotonic() - asked < limit or time.time() - lock.stat().st_mtime < limit:
        return False
    if process := process_id(path):
        os.kill(process, signal.SIGKILL)
    return True


def launch(path: Path, deadline: float) -> None:
    """Starts the process, detached; says why if it ends without being able to mask."""
    # Why: left behind by a shell that ends at once, it is no longer a child of the agent whose end would take it along.
    with subprocess.Popen(
        ["/bin/sh", "-c", '"$0" -m lib.masking.service "$1" &', sys.executable, str(path)],
        cwd=config.BASE_DIR,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    ) as process:
        said = b""
        while READY not in said.splitlines():
            told, _, _ = select.select([process.stdout], [], [], max(0, deadline - time.monotonic()))
            if not told:
                raise MaskingUnavailable("the masking process is still starting")
            if not (chunk := os.read(process.stdout.fileno(), 1 << 16)):
                # Why: it has read no ticket yet, so its last words, an exception's, quote none.
                last_words = said.decode(errors="replace").strip().rpartition("\n")[2][:200]
                raise MaskingUnavailable(f"the masking process cannot start: {last_words or 'killed'}")
            said += chunk


def exchange(path: Path, request: bytes, deadline: float) -> Any:
    with socket.socket(socket.AF_UNIX) as link:
        link.settimeout(max(0.1, deadline - time.monotonic()))
        link.connect(str(path))
        link.sendall(request)
        link.shutdown(socket.SHUT_WR)
        answer = b""
        while chunk := link.recv(1 << 16):
            answer += chunk
            link.settimeout(max(0.1, deadline - time.monotonic()))
        return json.loads(answer)


def ask(path: Path, request: dict, deadline: float) -> Any:
    """The process's answer to one request, short enough for every reader to have its turn."""
    body = json.dumps(request).encode()
    asked = time.monotonic()
    stops = 0
    while stops < 3 and time.monotonic() < deadline:
        try:
            answer = exchange(path, body, deadline)
        except FileNotFoundError, ConnectionRefusedError, BlockingIOError:
            if process_id(path) is None:
                launch(path, deadline)
            else:
                time.sleep(0.1)
        except ConnectionError, ValueError:
            # Why: an answer cut short, or none: the process was stopped, by the memory guard for instance.
            stops += 1
        except TimeoutError:
            if stop_if_stuck(path, asked):
                raise MaskingUnavailable("the masking process did not answer") from None
            break
        else:
            if "refused" in answer:
                raise TicketNotMasked(answer["refused"])
            return answer["done"]
    if stops == 3:
        raise MaskingUnavailable("the masking process was stopped three times")
    if process_id(path) is not None and not path.exists():
        raise MaskingUnavailable("the masking process is still starting")
    raise OutOfTime


def encodable(text: str) -> str:
    """Zendesk sometimes sends half of a surrogate pair, which the model's tokenizer refuses."""
    return text.encode("utf-8", "replace").decode()


def mask_ticket(
    zones: list[Zone], requester: Requester, staff: list[str], deadline: Optional[float] = None
) -> MaskedTicket:
    """The ticket's texts with its users replaced by labels, and those labels; raises MaskingUnavailable otherwise."""
    deadline = deadline or time.monotonic() + PATIENCE_SEC
    path = socket_path()
    texts = [encodable(zone.text) for zone in zones]
    try:
        outage.private_run_dir()
        names = [
            [
                name._replace(start=offset + name.start, end=offset + name.end)
                for offset, piece in (pieces(text) if zone.reads_names else ())
                for name in (
                    Found(*found) for found in ask(path, {"piece": [piece, zone.author, requester.type]}, deadline)
                )
            ]
            for zone, text in zip(zones, texts, strict=True)
        ]
        ticket = {
            "zones": [[zone.kind, zone.author, text] for zone, text in zip(zones, texts, strict=True)],
            "requester": [encodable(requester.name), requester.email, requester.type],
            "staff": staff,
            "names": names,
        }
        masked = MaskedTicket(**ask(path, ticket, deadline))
        outage.clear()
    except TicketNotMasked:
        raise
    except (MaskingUnavailable, OSError) as error:
        cause = str(error) if isinstance(error, MaskingUnavailable) else type(error).__name__
        outage.record(cause)
        raise MaskingUnavailable(cause) from None
    return masked
