"""Garde-fou mémoire : tue l'agent le plus gourmand avant que le conteneur ne se fige."""

import asyncio
import logging
from operator import itemgetter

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


def check(backends: list[AgentBackend]) -> None:
    """Au-delà du seuil, tue l'agent dont l'arbre de processus occupe le plus de mémoire."""
    pressure = memory_introspect.container_pressure()
    if pressure is None or pressure[0] < pressure[1] * config.MEMORY_GUARD_THRESHOLD:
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
