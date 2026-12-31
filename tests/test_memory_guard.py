"""Tests for web/memory_guard — tue l'agent le plus gourmand quand le conteneur manque de mémoire."""

import asyncio
import logging
import math
import signal

import pytest

from web import memory_guard
from web.agents.base import AgentBackend
from web.agents.cli import CLIBackend

MIB = 1024 * 1024
LIMIT = 2048 * MIB
TREES = {44: 400 * MIB, 11: 300 * MIB, 22: 1200 * MIB, 33: 500 * MIB}


@pytest.fixture(autouse=True)
def masking_pid(mocker):
    return mocker.patch("web.memory_guard.process_id", return_value=None)


def make_backend(mocker, pids):
    backend = mocker.MagicMock(spec=CLIBackend)
    backend.agent_pids.return_value = pids
    return backend


def run_check(mocker, used, backends):
    mocker.patch("web.memory_guard.memory_introspect.container_pressure", return_value=(used, LIMIT))
    mocker.patch("web.memory_guard.process_tree.tree_memory", side_effect=TREES.get)
    memory_guard.check(backends)


@pytest.mark.parametrize("used", [math.ceil(LIMIT * 0.85), LIMIT, LIMIT + 512 * MIB])
def test_at_or_above_the_threshold_the_heaviest_agent_is_killed(mocker, used):
    light = make_backend(mocker, {"conv-a": 11})
    heavy = make_backend(mocker, {"conv-b": 22, "conv-c": 33})

    run_check(mocker, used, [light, heavy])

    heavy.kill_for_memory.assert_called_once_with("conv-b", 1200 * MIB)
    light.kill_for_memory.assert_not_called()


@pytest.mark.parametrize(
    ("used", "is_agent_killed"),
    # Sans les 400 Mio du masquage, 2 000 Mio repassent sous les 85 % de 2 Gio (1 741) ; 2 200, non.
    [(2000, False), (2200, True)],
)
def test_the_masking_process_is_killed_before_any_agent(mocker, masking_pid, used, is_agent_killed):
    masking_pid.return_value = 44
    kill_tree = mocker.patch("web.memory_guard.process_tree.kill_tree")
    backend = make_backend(mocker, {"conv-b": 22})

    run_check(mocker, used * MIB, [backend])

    kill_tree.assert_called_once_with(44, signal.SIGKILL)
    assert backend.kill_for_memory.called is is_agent_killed


def test_below_the_threshold_nothing_is_measured_nor_killed(mocker):
    backend = make_backend(mocker, {"conv-b": 22})
    tree_memory = mocker.patch("web.memory_guard.process_tree.tree_memory")
    mocker.patch(
        "web.memory_guard.memory_introspect.container_pressure", return_value=(math.ceil(LIMIT * 0.85) - 1, LIMIT)
    )

    memory_guard.check([backend])

    tree_memory.assert_not_called()
    backend.kill_for_memory.assert_not_called()


def test_outside_a_limited_container_nothing_happens(mocker):
    backend = make_backend(mocker, {"conv-b": 22})
    mocker.patch("web.memory_guard.memory_introspect.container_pressure", return_value=None)

    memory_guard.check([backend])

    backend.agent_pids.assert_not_called()


def test_without_any_agent_running_nothing_is_killed(mocker):
    backend = make_backend(mocker, {})

    run_check(mocker, LIMIT, [backend])

    backend.agent_pids.assert_called_once()
    backend.kill_for_memory.assert_not_called()


def test_a_backend_without_subprocess_is_ignored(mocker):
    other = mocker.MagicMock(spec=AgentBackend)
    heavy = make_backend(mocker, {"conv-b": 22})

    run_check(mocker, LIMIT, [other, heavy])

    heavy.kill_for_memory.assert_called_once()


def test_the_kill_is_logged_with_conversation_container_and_tree_memory(mocker, caplog):
    caplog.set_level(logging.ERROR, logger="web.memory_guard")

    run_check(mocker, LIMIT, [make_backend(mocker, {"conv-b": 22})])

    assert caplog.records[0].levelno == logging.ERROR
    assert caplog.records[0].getMessage() == (
        "Garde-fou mémoire : agent tué conversation=conv-b memoire_conteneur=2048/2048MiB memoire_agent=1200MiB"
    )


def test_watch_checks_the_backends_every_interval(mocker):
    mocker.patch("web.memory_guard.config.MEMORY_GUARD_INTERVAL", 0.01)
    check = mocker.patch("web.memory_guard.check")
    backends = [mocker.MagicMock()]

    async def _run():
        task = asyncio.create_task(memory_guard.watch(backends))
        await asyncio.sleep(0.1)
        task.cancel()

    asyncio.run(_run())

    assert check.call_count >= 2
    check.assert_called_with(backends)
