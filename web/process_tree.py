"""Arbre de processus d'un agent, lu dans /proc : sa mémoire et son arrêt, descendants compris."""

import logging
import os
from pathlib import Path
from typing import NamedTuple

logger = logging.getLogger(__name__)

PROC = Path("/proc")


class Process(NamedTuple):
    pid: int
    ppid: int
    pgid: int
    memory: int


def processes() -> list[Process]:
    """Chaque processus visible, avec sa mémoire résidente plus swappée en octets ; vide hors Linux."""
    found = []
    for folder in PROC.iterdir() if PROC.is_dir() else []:
        if not folder.name.isdigit():
            continue
        try:
            status = (folder / "status").read_text()
        except OSError:
            logger.debug("Processus %s disparu pendant la lecture de /proc", folder.name)
            continue
        fields = {key: value.split() for key, _, value in (line.partition(":") for line in status.splitlines())}
        memory = sum(int(fields.get(key, ["0"])[0]) * 1024 for key in ("VmRSS", "VmSwap"))
        found.append(Process(int(folder.name), int(fields["PPid"][0]), int(fields["NSpgid"][0]), memory))
    return found


def tree(root: int) -> list[Process]:
    """Le processus racine et tous ses descendants ; vide s'il n'existe plus."""
    table = processes()
    members = [p for p in table if p.pid == root]
    for member in members:
        members.extend(p for p in table if p.ppid == member.pid)
    return members


def tree_memory(root: int) -> int:
    return sum(p.memory for p in tree(root))


def kill_tree(root: int, sig: int) -> None:
    """Signale chaque groupe de processus de l'arbre, jamais celui du serveur lui-même."""
    # Why: le Bash de Claude CLI tourne dans sa propre session ; signaler le seul groupe du CLI le laisserait vivre.
    for pgid in ({root} | {p.pgid for p in tree(root)}) - {os.getpgrp()}:
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            logger.debug("Groupe %s déjà terminé", pgid)
