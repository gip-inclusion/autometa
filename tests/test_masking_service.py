"""The masking process, run here on its own socket with an invented name finder."""

import fcntl
import json
import os
import signal
import socket
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest

from lib.masking import client, service
from lib.masking.ticket import Found


@pytest.fixture
def path():
    # Why: a Unix socket's path is limited to about 100 characters, which pytest's folders pass on macOS.
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        socket_path = Path(folder) / "s.sock"
        socket_path.with_suffix(".lock").touch()
        yield socket_path


@pytest.fixture
def alarm():
    """The process takes over the alarm signal; the test session gets it back."""
    before = signal.getsignal(signal.SIGALRM)
    yield
    signal.signal(signal.SIGALRM, before)


def find(text, author, requester_type):
    if "BOOM" in text:
        raise ValueError(text)
    while "STUCK" in text:
        time.sleep(0.01)
    return [Found(0, len(text), 0.9)]


def send(path, request):
    with socket.socket(socket.AF_UNIX) as link:
        link.settimeout(5)
        link.connect(str(path))
        link.sendall(request)
        link.shutdown(socket.SHUT_WR)
        return b"".join(iter(lambda: link.recv(1 << 16), b""))


def piece(text):
    return json.dumps({"piece": [text, "requester", None]}).encode()


def serve(mocker, path, *requests):
    """What the process answers to each request in turn, then to nobody: it stops by itself."""
    mocker.patch.object(service, "IDLE_SEC", 0.3)
    # Why: a signal handler is only accepted in the main thread; the readers take the other one.
    with ThreadPoolExecutor(1) as readers:
        answers = []
        service.serve(path, find, lambda: answers.extend(readers.submit(send, path, r) for r in requests))
        return [answer.result() for answer in answers]


def test_it_finds_names_then_masks_the_ticket(mocker, path, alarm):
    ticket = {
        "zones": [["message", "requester", "Le salarié Théo Marchadier attend"]],
        "requester": ["", "", "employeur_siae"],
        "staff": [],
        "names": [[[11, 26, 0.9]]],
    }

    found, masked = serve(mocker, path, piece("Théo"), json.dumps(ticket).encode())

    assert json.loads(found) == {"done": [[0, 4, 0.9, 0, 0]]}
    assert json.loads(masked) == {
        "done": {"texts": ["Le salarié T. M. [USAGER 1] attend"], "labels": [["T. M. [USAGER 1]"]]}
    }


@pytest.mark.parametrize("broken", [b"", b'{"piece": ["Marchadier'], ids=["nothing sent", "cut short"])
def test_a_broken_request_gets_no_answer_and_the_next_one_does(mocker, path, alarm, broken):
    nothing, answer = serve(mocker, path, broken, piece("Théo"))

    assert nothing == b""
    assert "done" in json.loads(answer)


def test_an_error_is_told_by_its_name_alone_and_the_next_request_is_answered(mocker, path, alarm):
    refusal, answer = serve(mocker, path, piece("BOOM Théo Marchadier"), piece("Théo"))

    assert json.loads(refusal) == {"refused": "ValueError"}
    assert "done" in json.loads(answer)


def test_a_request_past_its_time_is_refused_and_the_next_one_is_answered(mocker, path, alarm):
    mocker.patch.object(service, "REQUEST_SEC", 0.1)

    refusal, answer = serve(mocker, path, piece("STUCK"), piece("Théo"))

    assert json.loads(refusal) == {"refused": client.TOO_LONG}
    assert "done" in json.loads(answer)


def test_it_takes_the_place_of_a_dead_process_and_shows_when_it_last_worked(mocker, path, alarm):
    path.touch()
    lock = path.with_suffix(".lock")
    os.utime(lock, (0, 0))

    (answer,) = serve(mocker, path, piece("Théo"))

    assert "done" in json.loads(answer)
    assert time.time() - lock.stat().st_mtime < 60


def test_it_holds_its_lock_and_gives_its_number_while_it_serves(mocker, path):
    mocker.patch.object(service.sys, "argv", ["service", str(path)])
    mocker.patch.object(service, "fetch_model")
    mocker.patch.object(service, "NameFinder")
    seen = []
    mocker.patch.object(service, "serve", side_effect=lambda *_: seen.append(client.process_id(path)))

    service.main()

    assert seen == [os.getpid()]
    assert client.process_id(path) is None


def test_a_second_process_leaves_the_place_to_the_first(mocker, path):
    mocker.patch.object(service.sys, "argv", ["service", str(path)])
    tell_ready = mocker.patch.object(service, "tell_ready")
    finder = mocker.patch.object(service, "NameFinder")
    lock = path.with_suffix(".lock")
    lock.write_text("1234")

    with lock.open() as first:
        fcntl.flock(first, fcntl.LOCK_EX)
        service.main()

        assert client.process_id(path) == 1234
    tell_ready.assert_called_once()
    finder.assert_not_called()


@contextmanager
def outputs(mocker):
    """The pipe a starting process shares with its reader; set in the test, as pytest puts its own outputs back."""
    reading, writing = os.pipe()
    with os.fdopen(writing, "w") as stdout, os.fdopen(os.dup(writing), "w") as stderr:
        mocker.patch.object(service.sys, "stdout", stdout)
        mocker.patch.object(service.sys, "stderr", stderr)
        try:
            yield reading, (stdout, stderr)
        finally:
            mocker.stopall()


def test_nothing_it_writes_once_ready_reaches_its_reader(mocker):
    with outputs(mocker) as (reading, written), os.fdopen(reading, "rb") as reader:
        service.tell_ready()
        for output in written:
            output.write("Théo Marchadier")
            output.flush()

        assert reader.read() == client.READY + b"\n"


def test_it_goes_on_when_the_reader_that_started_it_is_gone(mocker):
    with outputs(mocker) as (reading, (stdout, _)):
        os.close(reading)

        service.tell_ready()

        assert os.fstat(stdout.fileno()).st_rdev == os.stat(os.devnull).st_rdev
