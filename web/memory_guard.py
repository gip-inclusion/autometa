"""Garde-fou mémoire : arrête le masquage, puis l'agent le plus gourmand, avant que le conteneur ne se fige."""

import asyncio
import logging
import signal
from operator import itemgetter

from lib.masking.client import process_id
from web import config, memory_introspect, process_tree
from web.agents.base import AgentBackend
from web.agents.cli import CLIBackend

logger = logging.getLogger(__name__)

MIB = 1024 * 1024


def agents(backends: list[AgentBackend]) -> list[tuple[int, CLIBackend, str]]:
    """La mémoire de l'arbre de processus de chaque agent en cours, avec son moteur et sa conversation."""
    return [
        (process_tree.tree_memory(pid), backend, conv_id)
        for backend in backends
        if isinstance(backend, CLIBackend)
        for conv_id, pid in backend.agent_pids().items()
    ]


def masking() -> tuple[int, int]:
    """Le processus de masquage des tickets et sa mémoire ; (0, 0) s'il ne tourne pas."""
    pid = process_id() or 0
    return pid, process_tree.tree_memory(pid) if pid else 0


def check(backends: list[AgentBackend]) -> None:
    """Au-delà du seuil, tue le processus de masquage, puis au besoin l'agent qui occupe le plus de mémoire."""
    pressure = memory_introspect.container_pressure()
    if pressure is None or pressure[0] < pressure[1] * config.MEMORY_GUARD_THRESHOLD:
        return
    # Why: le processus de masquage repart en quelques secondes et ses lecteurs redemandent ; un agent tué, lui,
    # interrompt quelqu'un. Il cède donc le premier, et un agent ne suit que si cela ne suffit pas.
    pid, size = masking()
    if size:
        logger.error(
            "Garde-fou mémoire : processus de masquage tué memoire_conteneur=%d/%dMiB memoire=%dMiB",
            pressure[0] // MIB,
            pressure[1] // MIB,
            size // MIB,
        )
        process_tree.kill_tree(pid, signal.SIGKILL)
        if pressure[0] - size < pressure[1] * config.MEMORY_GUARD_THRESHOLD:
            return
    running = agents(backends)
    if not running:
        return
    memory, backend, conv_id = max(running, key=itemgetter(0))
    logger.error(
        "Garde-fou mémoire : agent tué conversation=%s memoire_conteneur=%d/%dMiB memoire_agent=%dMiB",
        conv_id,
        pressure[0] // MIB,
        pressure[1] // MIB,
        memory // MIB,
    )
    backend.kill_for_memory(conv_id, memory)


async def watch(backends: list[AgentBackend]) -> None:
    while True:
        await asyncio.sleep(config.MEMORY_GUARD_INTERVAL)
        check(backends)
