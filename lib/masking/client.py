"""Has a ticket masked by the container's masking process, started on demand and shared by every reader."""

import fcntl
import hashlib
import json
import os
import select
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

from web import config

from .ticket import Requester, Zone

# Why: an agent's command is cut at 120 s; the refusal must come before, with its reason.
PATIENCE_SEC = 75
# First byte of an answer, sent before the work: a reader then knows whether its own ticket broke the process.
STARTED = b"!"


class MaskingUnavailable(Exception):
    """No masked ticket could be produced; never holds any of its text."""


class MaskedTicket(NamedTuple):
    texts: list[str]
    labels: list[list[str]]


def run_dir() -> Path:
    """The folder of the socket, readable by this system user only."""
    folder = config.WORKDIR_ROOT / f"autometa-masking-{os.getuid()}"
    folder.mkdir(mode=0o700, exist_ok=True)
    status = folder.lstat()
    if status.st_uid != os.getuid() or status.st_mode & 0o077:
        raise MaskingUnavailable(f"{folder} is open to other users")
    return folder


def socket_path() -> Path:
    """One socket per version of this package: a process started by older code is never asked."""
    version = hashlib.sha256()
    for source in sorted(Path(__file__).parent.glob("*.py")):
        version.update(source.read_bytes())
    return run_dir() / f"{version.hexdigest()[:12]}.sock"


def is_running(path: Path) -> bool:
    """True while a masking process holds its lock, from its start to its end."""
    with path.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def launch(deadline: float) -> bool:
    """Starts the process, which detaches itself; False if it ended without being able to mask."""
    with subprocess.Popen(
        [sys.executable, "-m", "lib.masking.service"],
        cwd=config.BASE_DIR,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as process:
        told, _, _ = select.select([process.stdout], [], [], max(0, deadline - time.monotonic()))
        return bool(told and process.stdout.read(1))


def ask(path: Path, request: bytes, deadline: float) -> bytes:
    with socket.socket(socket.AF_UNIX) as link:
        link.settimeout(max(0.1, deadline - time.monotonic()))
        link.connect(str(path))
        link.sendall(request)
        link.shutdown(socket.SHUT_WR)
        answer = b""
        while chunk := link.recv(1 << 16):
            answer += chunk
            link.settimeout(max(0.1, deadline - time.monotonic()))
        return answer


def encodable(text: str) -> str:
    """Zendesk sometimes sends half of a surrogate pair, which the model's tokenizer refuses."""
    return text.encode("utf-8", "replace").decode()


def mask_ticket(zones: list[Zone], requester: Requester, staff: list[str]) -> MaskedTicket:
    """The ticket's texts with its users replaced by labels, and those labels; raises MaskingUnavailable otherwise."""
    request = json.dumps({
        "zones": [[zone.kind, zone.author, encodable(zone.text)] for zone in zones],
        "requester": [encodable(requester.name), requester.email, requester.type],
        "staff": staff,
    }).encode()
    path = socket_path()
    deadline = time.monotonic() + PATIENCE_SEC
    crashes = 0
    while time.monotonic() < deadline and crashes < 2:
        try:
            answer = ask(path, request, deadline)
        except FileNotFoundError, ConnectionRefusedError:
            if is_running(path):
                time.sleep(0.1)
            elif not launch(deadline):
                raise MaskingUnavailable("the masking process cannot start") from None
            continue
        except ConnectionError:
            continue
        except TimeoutError:
            break
        if answer == STARTED:
            crashes += 1
        elif answer:
            return MaskedTicket(**json.loads(answer.removeprefix(STARTED)))
    raise MaskingUnavailable("the masking process is too slow or crashed")
