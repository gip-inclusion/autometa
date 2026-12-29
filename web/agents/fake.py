"""Moteur factice des parcours de navigateur : chaque tour est scénarisé par des marqueurs dans le message."""

import asyncio
import re
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

from web import memories

from .base import AgentBackend, AgentMessage


async def stopped(stop: asyncio.Event, timeout: float) -> bool:
    """Attend au plus `timeout` secondes qu'on arrête le tour ; vrai s'il a été arrêté."""
    try:
        await asyncio.wait_for(stop.wait(), timeout)
    except TimeoutError:
        return False
    return True


class FakeBackend(AgentBackend):
    """Répond sans modèle selon [tools:N], [slow:N], [hang], [error], [limit], [silent], [who], [memory] ; sinon une réponse factice."""

    def __init__(self):
        self._stops: dict[str, asyncio.Event] = {}

    async def send_message(
        self,
        conversation_id: str,
        message: str,
        history: list[dict],
        session_id: str | None = None,
        user_email: str | None = None,
        model: str | None = None,
    ) -> AsyncIterator[AgentMessage]:
        stop = self._stops[conversation_id] = asyncio.Event()
        markers = {
            name: int(count or 1)
            for name, count in re.findall(r"\[(slow|tools|error|limit|hang|silent|who|memory)(?::(\d+))?\]", message)
        }
        try:
            for i in range(markers.get("tools", 0)):
                yield AgentMessage(type="tool_use", content={"tool": "Bash", "input": {"command": f"echo {i}"}})
                yield AgentMessage(type="tool_result", content={"tool": "Bash", "output": str(i)})
            for i in range(markers.get("slow", 0)):
                if await stopped(stop, 1):
                    return
                yield AgentMessage(type="assistant", content=f"Morceau {i + 1}.")
            if "hang" in markers:
                await stop.wait()
                return
            if "memory" in markers:
                said = memories.Change("add", section="other", text=message.replace("[memory]", ""))
                await asyncio.to_thread(memories.change, conversation_id, user_email, said, False)
            if "error" in markers:
                yield AgentMessage(type="error", content="Erreur factice.")
            elif "limit" in markers:
                # Why: la limite marque le moteur bloqué jusqu'à sa reprise ; courte, elle ne gêne pas les tours suivants.
                reset = datetime.now(timezone.utc) + timedelta(seconds=5)
                yield AgentMessage(type="limit", content="Limite d'usage factice.", raw={"reset": reset.isoformat()})
            elif "silent" not in markers:
                # Why: [who] fait dire au moteur au nom de qui le tour lui est arrivé, pour éprouver cette identité.
                named = f" (au nom de {user_email})" if "who" in markers else ""
                yield AgentMessage(type="assistant", content=f"Réponse factice : {message}{named}")
        finally:
            if self._stops.get(conversation_id) is stop:
                del self._stops[conversation_id]

    async def cancel(self, conversation_id: str) -> bool:
        stop = self._stops.get(conversation_id)
        if stop is None:
            return False
        stop.set()
        return True

    def is_running(self, conversation_id: str) -> bool:
        return conversation_id in self._stops
