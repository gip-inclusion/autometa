"""Task runner: distributed agent execution via Redis.

Each uvicorn worker runs a consumer loop that picks tasks from a shared Redis
list. SSE notifications use Redis pub/sub so any worker can serve any stream.
"""

import asyncio
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime

import sentry_sdk
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError

from lib.api_signals import parse_api_signals
from lib.failure_detection import extract_snippet, find_failure_marker, record_failure
from lib.tool_taxonomy import classify_tool
from web.catchup import build_catchup
from web.engine_limits import limit_key

from . import complexity, config, session_sync, uploads
from .agents import get_agent
from .alerts import notify_alert_channel
from .database import store
from .db import get_engine
from .helpers import format_future_date, utcnow
from .otel import SpanStack, extract_trace_context, inject_trace_headers
from .redis_conn import get_redis
from .request_context import reset_conversation_id, set_conversation_id
from .sentry import set_user_context

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)

PREFIX = "autometa"


def schema_ready() -> bool:
    """False on a fresh DB whose migrations haven't run yet (first deploy, review apps)."""
    # Why: Scalingo boots the container before the postdeploy migration runs, so startup
    # recovery must tolerate a not-yet-created schema instead of crashing the boot.
    return inspect(get_engine()).has_table("conversations")


@dataclass
class EngineTurn:
    """Ce qu'un moteur reçoit pour un tour : sa session native et les tours d'autres moteurs qu'il a manqués."""

    backend: str
    session_id: str
    history: list[dict]
    question_id: int


@dataclass
class RunUsage:
    seen_ids: set[str] = field(default_factory=set)
    output_total: int = 0
    last_model: str | None = None


class TaskRunner:
    def __init__(self):
        self._running: dict[str, asyncio.Task] = {}
        self._cancelled_runs: set[asyncio.Task] = set()
        self._cancel_tasks: dict[str, asyncio.Task] = {}
        self._worker_id = uuid.uuid4().hex[:12]
        self._consumer_task: asyncio.Task | None = None
        self._heartbeat_task: asyncio.Task | None = None
        self._sweep_task: asyncio.Task | None = None

    async def startup(self):
        # Why: un nom de moteur invalide doit faire échouer le déploiement, pas chaque tour — sinon
        # la faute ne se révèle qu'au premier reroutage, en plein incident, conversation par conversation.
        if config.AGENT_FALLBACK_BACKEND == config.AGENT_BACKEND:
            raise ValueError("AGENT_FALLBACK_BACKEND doit différer d'AGENT_BACKEND")
        for name in engines():
            get_agent(name)
        r = await get_redis()
        await self._recover_stuck(r)
        self._consumer_task = asyncio.create_task(self._consumer_loop())
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        self._sweep_task = asyncio.create_task(self._sweep_loop())
        logger.info(
            "Task runner started (worker=%s, max_concurrent=%s)",
            self._worker_id,
            config.MAX_CONCURRENT_AGENTS,
        )

    async def shutdown(self):
        for task in (self._consumer_task, self._heartbeat_task, self._sweep_task):
            if task:
                task.cancel()
        for task in self._cancel_tasks.values():
            task.cancel()
        for task in self._running.values():
            task.cancel()
        if self._running:
            await asyncio.gather(*self._running.values(), return_exceptions=True)
        r = await get_redis()
        await r.delete(f"{PREFIX}:worker:{self._worker_id}")
        logger.info("Task runner stopped")

    async def submit(
        self,
        conv_id: str,
        prompt: str,
        history: list[dict],
        user_email: str | None = None,
        session_id: str | None = None,
    ):
        r = await get_redis()
        # Why: a prior cancel/run leaves done:{conv} (TTL 600s); clear it so the new run's
        # SSE stream doesn't see is_done()=True and close immediately.
        await r.delete(f"{PREFIX}:done:{conv_id}")
        payload = json.dumps({
            "conv_id": conv_id,
            "prompt": prompt,
            "history": history,
            "session_id": session_id,
            "user_email": user_email,
            "trace_headers": inject_trace_headers(),
        })
        await r.rpush(f"{PREFIX}:tasks", payload)

    async def cancel(self, conv_id: str) -> bool:
        r = await get_redis()
        question_id = store.last_user_message_id(conv_id)
        # Why: le créneau, puis needs_response, se libèrent avant les jusqu'à 5 s de l'arrêt des moteurs — un renvoi
        # accepté entre-temps serait sinon refusé (409) ou écarté par le consommateur, qui croirait la conversation
        # encore prise. La libération se fait ici, une seule fois ; le run annulé ne libère plus rien à sa fin.
        cancelled = self._running.pop(conv_id, None)
        if cancelled:
            self._cancelled_runs.add(cancelled)
            await r.delete(f"{PREFIX}:running:{conv_id}")
        store.end_turn(conv_id, flush=False)
        await r.publish(f"{PREFIX}:cancel:{conv_id}", "1")
        if cancelled:
            await self._cancel_all_backends(conv_id)
        store.add_message(conv_id, "assistant", "*Interrompu.*")
        await self.notify_done(conv_id, question_id)
        return True

    async def _cancel_all_backends(self, conv_id: str) -> None:
        for name in engines():
            await get_agent(name).cancel(conv_id)

    async def notify(self, conv_id: str, event: str = "update"):
        r = await get_redis()
        await r.publish(f"{PREFIX}:conv:{conv_id}", event)

    async def notify_done(self, conv_id: str, question_id: int):
        r = await get_redis()
        await r.set(f"{PREFIX}:done:{conv_id}", str(question_id), ex=600)
        await r.publish(f"{PREFIX}:conv:{conv_id}", f"done:{question_id}")

    async def is_done(self, conv_id: str, question_id: int) -> bool:
        r = await get_redis()
        closed = await r.get(f"{PREFIX}:done:{conv_id}")
        return closed is not None and int(closed) >= question_id

    async def cleanup(self, conv_id: str):
        r = await get_redis()
        await r.delete(f"{PREFIX}:done:{conv_id}")

    async def subscribe(self, conv_id: str):
        r = await get_redis()
        pubsub = r.pubsub()
        await pubsub.subscribe(f"{PREFIX}:conv:{conv_id}")
        return pubsub

    async def _consumer_loop(self):
        r = await get_redis()
        while True:
            conv_id = None
            try:
                if len(self._running) >= config.MAX_CONCURRENT_AGENTS:
                    await asyncio.sleep(0.5)
                    continue
                result = await r.blpop(f"{PREFIX}:tasks", timeout=1)
                if result is None:
                    continue
                _, payload_str = result
                payload = json.loads(payload_str)
                conv_id = payload["conv_id"]
                if conv_id in self._running:
                    continue
                # Skip stale tasks (already handled or cancelled)
                conv = store.get_conversation(conv_id, include_messages=False)
                if not conv or not conv.needs_response:
                    continue
                await r.set(f"{PREFIX}:running:{conv_id}", self._worker_id, ex=300)
                turn = await asyncio.to_thread(prepare_turn, conv_id, await pick_backend())
                # Why: "sentry_trace" was the pre-OTel key. Keep one release for rolling deploys.
                trace_headers = payload.get("trace_headers") or payload.get("sentry_trace") or {}
                task = asyncio.create_task(
                    self._run_agent(conv_id, payload["prompt"], payload.get("user_email"), trace_headers, turn)
                )
                self._running[conv_id] = task
            except Exception:
                # Why: one bad task (DB/Redis blip, malformed payload) must never kill the loop
                # and strand every future conversation (silent consumer death, 2026-06-12 outage).
                logger.exception("consumer loop failed handling task (conv=%s)", conv_id)
                if conv_id:
                    try:
                        await self._release_conversation(r, conv_id, "*Une erreur s'est produite, merci de réessayer.*")
                    except Exception:
                        # Why: recovery hits the same DB/Redis that may still be down; never let it
                        # re-kill the loop. The periodic sweep reconciles this conversation later.
                        logger.exception("consumer recovery failed (conv=%s)", conv_id)
                await asyncio.sleep(0.5)

    async def _heartbeat_loop(self):
        r = await get_redis()
        while True:
            try:
                await r.set(f"{PREFIX}:worker:{self._worker_id}", "1", ex=30)
                for conv_id in list(self._running):
                    await r.expire(f"{PREFIX}:running:{conv_id}", 300)
            except Exception:
                # Why: a Redis blip must not kill the heartbeat — the reconcile liveness check
                # and the periodic sweep both rely on it refreshing the worker/running keys.
                logger.exception("heartbeat loop iteration failed")
            await asyncio.sleep(10)

    async def _alert_usage_limit_once(self, reset_iso: str | None):
        # Why: une limite d'usage frappe plusieurs conversations d'affilée — une seule alerte Slack
        # par fenêtre de reprise (clé Redis NX), les suivantes sont avalées.
        if not reset_iso:
            return
        try:
            r = await get_redis()
            first = await r.set(f"{PREFIX}:limit-alert:{reset_iso}", "1", nx=True, ex=6 * 3600)
            if not first:
                return
            resume = format_future_date(datetime.fromisoformat(reset_iso))
            await asyncio.to_thread(
                notify_alert_channel,
                f":warning: Limite d'utilisation du modèle atteinte. Accès rétabli {resume} (heure de Paris).",
            )
        except Exception:
            # Why: alerte best-effort — une panne Redis/Slack ne doit pas casser la boucle consumer.
            logger.exception("usage-limit Slack alert failed")

    async def _maybe_alert_complexity(self, conv_id: str):
        # Why: best-effort suggestion — a failure here must never turn a successful turn into an error.
        try:
            conv = store.get_conversation(conv_id, include_messages=True)
            if not conv or complexity.already_alerted(conv.messages):
                return
            reasons = complexity.evaluate(conv.messages)
            if not reasons:
                return
            logger.info("Conversation %s jugée complexe (%s)", conv_id, ", ".join(reasons))
            store.add_message(conv_id, "assistant", complexity.ALERT_MESSAGE)
            await self.notify(conv_id)
        except Exception:
            logger.exception("complexity alert failed (conv=%s)", conv_id)

    def _owns_conversation(self, conv_id: str) -> bool:
        """Cette tâche tient toujours le créneau : ni un cancel ni un run plus récent n'ont pris la main."""
        return self._running.get(conv_id) is asyncio.current_task()

    async def _abandon_conversation(self, conv_id: str, note: str | None) -> None:
        """Rend la conversation au sweep : on lâche le créneau d'abord, on tente la libération ensuite."""
        if not self._owns_conversation(conv_id):
            return
        # Why: sortir de _running d'abord — le heartbeat cesse alors de rafraîchir la clé running:,
        # qui expire, et le sweep peut réclamer la conversation même si la libération échoue.
        # L'ordre inverse dégraderait une reprise partielle en blocage définitif.
        self._running.pop(conv_id, None)
        try:
            r = await get_redis()
            await self._release_conversation(r, conv_id, note)
        except Exception:
            # Why: la libération tape sur les mêmes DB/Redis peut-être encore en panne ; ne jamais
            # laisser l'échec s'échapper. Le sweep périodique réconcilie cette conversation plus tard.
            logger.exception("release after failure failed (conv=%s)", conv_id)

    async def _release_conversation(self, r, conv_id, note):
        """Un-stick a conversation: drop the key, clear the running flag, tell the user, close the stream."""
        question_id = store.last_user_message_id(conv_id)
        await r.delete(f"{PREFIX}:running:{conv_id}")
        store.end_turn(conv_id, flush=False)
        store.add_message(conv_id, "assistant", note)
        await self.notify_done(conv_id, question_id)

    async def _reconcile_stuck(self, r, min_age_seconds, note, skip_queued=False):
        stuck = store.get_running_conversation_ids(older_than_seconds=min_age_seconds)
        if not stuck:
            return 0
        # Why: a conv still in the task queue is waiting for a free slot, not orphaned — don't
        # cancel it. Only the periodic sweep needs this; startup recovery clears the backlog.
        pending = set()
        if skip_queued:
            pending = {json.loads(t)["conv_id"] for t in await r.lrange(f"{PREFIX}:tasks", 0, -1)}
        cleared = 0
        for conv_id in stuck:
            if conv_id in pending:
                continue
            worker = await r.get(f"{PREFIX}:running:{conv_id}")
            if worker and await r.exists(f"{PREFIX}:worker:{worker}"):
                continue
            await self._release_conversation(r, conv_id, note)
            cleared += 1
        return cleared

    async def _recover_stuck(self, r):
        if not schema_ready():
            logger.warning("Schema not migrated yet (no conversations table); skipping startup recovery")
            return
        try:
            cleared = await self._reconcile_stuck(r, 0, "*Interrompu (redémarrage serveur).*")
        except RedisConnectionError, RedisTimeoutError:
            # Why: une file coupée au démarrage ne doit pas empêcher l'application de démarrer ; le
            # sweep périodique libère ces conversations une fois la file revenue, passé ses 15 min.
            logger.exception("Startup recovery skipped: Redis unavailable")
            return
        if cleared:
            logger.info("Cleared %s stuck conversations on startup", cleared)

    async def _sweep_loop(self):
        r = await get_redis()
        while True:
            # Why: reconciliation otherwise runs only at startup; a long-lived process that never
            # restarts accumulates zombies indefinitely. Live runs are protected by the worker-key
            # check, and convs still queued are skipped (skip_queued); the 15min age is a backstop.
            await asyncio.sleep(60)
            try:
                cleared = await self._reconcile_stuck(r, 900, "*Interrompu (tâche bloquée).*", skip_queued=True)
                if cleared:
                    logger.info("Swept %s stuck conversations", cleared)
            except Exception:
                # Why: a sweep glitch (DB/Redis blip) must never kill the loop it runs in.
                logger.exception("stuck-conversation sweep failed")

    async def _listen_cancel(self, conv_id: str):
        r = await get_redis()
        pubsub = r.pubsub()
        await pubsub.subscribe(f"{PREFIX}:cancel:{conv_id}")
        try:
            # Why: listen() lit sans délai explicite et retombe sur SOCKET_TIMEOUT — l'écoute tomberait
            # au premier silence de quelques secondes. Un délai explicite rend None au lieu de lever.
            msg = None
            while msg is None:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
            await self._cancel_all_backends(conv_id)
        finally:
            await pubsub.unsubscribe()
            await pubsub.aclose()

    async def _run_agent(
        self,
        conversation_id: str,
        prompt: str,
        user_email: str | None,
        trace_headers: dict | None,
        turn: EngineTurn,
    ):
        fallback = config.AGENT_FALLBACK_BACKEND

        try:
            # Why: le disque des serveurs est vidé à chaque redémarrage, et l'agent lit les pièces jointes par leur chemin ;
            # ici, dans la tâche de la conversation, un téléchargement lent ne retient pas la boucle qui sert tout le monde.
            await asyncio.to_thread(uploads.restore_conversation_files, conversation_id)
            may_reroute = bool(fallback) and turn.backend != fallback and not await is_limited(fallback)
            limit_reset, limit_message = await self._stream_turn(
                conversation_id, prompt, user_email, trace_headers, turn, release=not may_reroute
            )

            if limit_reset is None or not may_reroute:
                return

            try:
                # Why: un reroutage est un événement d'exploitation, pas une trace de debug — c'est
                # le seul signal qui dit à l'opérateur combien de conversations partent au secours.
                logger.warning(
                    "agent.backend.rerouted",
                    extra={
                        "session.id": conversation_id,
                        "agent.backend_from": turn.backend,
                        "agent.backend_to": fallback,
                        "agent.limit_reset": limit_reset,
                    },
                )
                fallback_turn = await asyncio.to_thread(prepare_turn, conversation_id, fallback)
            except Exception:
                # Why: la première passe a délibérément gardé la conversation ouverte pour le rejeu.
                # Sans ce filet elle resterait bloquée jusqu'au redémarrage du worker : le heartbeat
                # rafraîchit la clé running: tant que _running la contient, donc le sweep l'ignore.
                logger.exception("Fallback replay setup failed for %s", conversation_id)
                sentry_sdk.capture_exception()
                await self._abandon_conversation(conversation_id, limit_message)
                return

            # Why: gate strict — un cancel a sorti la conversation de _running et a déjà affiché
            # « Interrompu » ; rejouer ici streamerait une réponse dans un tour abandonné.
            if not self._owns_conversation(conversation_id):
                return

            await self._stream_turn(conversation_id, prompt, user_email, trace_headers, fallback_turn, release=True)
        except Exception:
            # Why: une exception hors du finally de _stream_turn (nom de moteur inconnu, par exemple)
            # laisserait la conversation dans _running : le heartbeat rafraîchirait sa clé running:
            # indéfiniment, le sweep l'ignorerait, et le créneau serait perdu jusqu'au redémarrage.
            logger.exception("Agent task failed outside the stream for %s", conversation_id)
            sentry_sdk.capture_exception()
            await self._abandon_conversation(conversation_id, "*Une erreur s'est produite, merci de réessayer.*")

    async def _stream_turn(
        self,
        conversation_id: str,
        prompt: str,
        user_email: str | None,
        trace_headers: dict | None,
        turn: EngineTurn,
        release: bool,
    ) -> tuple[str | None, str | None]:
        backend = get_agent(turn.backend)
        parent_ctx = extract_trace_context(trace_headers or {})

        my_task = asyncio.current_task()
        cancel_task = asyncio.create_task(self._listen_cancel(conversation_id))
        self._cancel_tasks[conversation_id] = cancel_task

        assistant_text_parts: list[str] = []
        assistant_msg_id: int | None = None
        all_assistant_texts: list[str] = []
        tool_spans = SpanStack()
        tool_call_count = 0
        tool_active_name: str | None = None
        tool_active_start: float | None = None
        agent_start = time.perf_counter()
        agent_status = "ok"
        limit_reset: str | None = None
        limit_message: str | None = None
        completed = False
        relaying = False
        run_usage = RunUsage()

        def _close_tool_log():
            nonlocal tool_active_name, tool_active_start
            if tool_active_name is None or tool_active_start is None:
                return
            duration_ms = round((time.perf_counter() - tool_active_start) * 1000, 2)
            logger.info(
                "agent.tool.completed",
                extra={
                    "tool.name": tool_active_name,
                    "tool.duration": duration_ms,
                    "session.id": conversation_id,
                },
            )
            tool_active_name = None
            tool_active_start = None

        with tracer.start_as_current_span(
            "agent.run",
            context=parent_ctx,
            attributes={"conversation_id": conversation_id, "agent_backend": turn.backend},
        ) as span:
            if user_email:
                set_user_context(user_email)
            sentry_sdk.set_tag("agent_backend", turn.backend)
            conv_token = set_conversation_id(conversation_id)

            try:
                async for event in backend.send_message(
                    conversation_id=conversation_id,
                    message=prompt,
                    history=turn.history,
                    session_id=turn.session_id,
                    user_email=user_email,
                ):
                    if event.type == "assistant":
                        assistant_text_parts.append(str(event.content))
                        append_mode = bool(getattr(event, "raw", {}).get("append"))
                        full_text = "".join(assistant_text_parts) if append_mode else "\n".join(assistant_text_parts)
                        if assistant_msg_id is None:
                            msg = store.add_message(conversation_id, "assistant", full_text)
                            assistant_msg_id = msg.id if msg else None
                        else:
                            store.update_message(assistant_msg_id, full_text)
                        _record_usage(conversation_id, event.raw, run_usage, turn.backend)
                        await self.notify(conversation_id)

                    elif event.type in ("tool_use", "tool_result"):
                        if event.type == "tool_use":
                            tool_call_count += 1
                            if config.TOOL_CALL_WARNING and tool_call_count == config.TOOL_CALL_WARNING:
                                logger.warning("Agent reached %d tool calls for %s", tool_call_count, conversation_id)
                            if config.MAX_TOOL_CALLS and tool_call_count >= config.MAX_TOOL_CALLS:
                                logger.warning(
                                    "Agent exceeded tool call budget (%d) for %s",
                                    config.MAX_TOOL_CALLS,
                                    conversation_id,
                                )
                                sentry_sdk.add_breadcrumb(
                                    message=f"Tool call budget exceeded: {tool_call_count}",
                                    category="agent",
                                    level="warning",
                                )
                                await backend.cancel(conversation_id)
                                store.add_message(
                                    conversation_id,
                                    "assistant",
                                    f"*Budget de {config.MAX_TOOL_CALLS} appels d'outils dépassé "
                                    "— arrêt automatique. Relancez avec une question plus ciblée.*",
                                )
                                await self.notify(conversation_id)
                                break
                            _close_tool_log()
                            tool_spans.pop()
                            tool_name = (
                                event.content.get("tool", "unknown") if isinstance(event.content, dict) else "unknown"
                            )
                            tool_spans.push(tracer, "agent.tool", {"tool.name": tool_name})
                            tool_active_name = tool_name
                            tool_active_start = time.perf_counter()
                            if assistant_text_parts:
                                all_assistant_texts.extend(assistant_text_parts)
                            assistant_msg_id = None
                            assistant_text_parts = []
                        elif event.type == "tool_result":
                            _close_tool_log()
                            tool_spans.pop()
                        content = _serialize_tool_event(event, conversation_id, user_email)
                        store.add_message(conversation_id, event.type, content)
                        await self.notify(conversation_id)

                    elif event.type == "system":
                        if event.raw.get("usage"):
                            _record_span_usage(event.raw["usage"])
                        if event.raw.get("subtype") == "api_retry":
                            store.add_message(conversation_id, "system", json.dumps(event.raw))
                            await self.notify(conversation_id)
                            relaying = False
                        # Why: le CLI répète « compacting » pendant qu'il résume ; la page n'a besoin que du début et de la
                        # fin, sauf après un nouvel essai d'API, qui a remplacé la ligne d'attente.
                        status = event.raw.get("status")
                        if event.raw.get("subtype") == "status" and (status == "compacting") != relaying:
                            relaying = not relaying
                            store.add_message(
                                conversation_id, "system", json.dumps({"subtype": "status", "status": status})
                            )
                            await self.notify(conversation_id)
                        _log_relay(conversation_id, event.raw, turn.backend)
                        if event.raw.get("type") == "result" and event.raw.get("usage"):
                            _record_thinking_tail(conversation_id, event.raw["usage"], run_usage, turn.backend)

                    elif event.type == "limit":
                        limit_reset = event.raw.get("reset")
                        limit_message = str(event.content)
                        agent_status = "error"
                        # Why: la clé est posée même sans secours — elle épargne aux titres et tags
                        # la série de retries d'un moteur épuisé.
                        await mark_backend_limited(turn.backend, limit_reset)
                        # Why: l'alerte est déjà dédupliquée par fenêtre de reprise, et en régime
                        # nominal toutes les conversations sont reroutées — la garder sous `release`
                        # revient à ne jamais prévenir que le moteur primaire est épuisé.
                        await self._alert_usage_limit_once(limit_reset)
                        if release:
                            store.add_message(conversation_id, "limit", limit_notice(limit_message, limit_reset))
                            await self.notify(conversation_id)

                    elif event.type == "error":
                        store.add_message(
                            conversation_id,
                            "assistant",
                            f"*Une erreur est survenue côté agent : {str(event.content)[:500]}*",
                        )
                        await self.notify(conversation_id)
                        agent_status = "error"

                    # Why: raw holds the full CLI JSON event — can be MBs for tool results
                    event.raw = {}
                else:
                    # Why: le budget d'outils sort par `break` — un tour arrêté là n'est pas fini.
                    completed = True

                if assistant_text_parts:
                    all_assistant_texts.extend(assistant_text_parts)

                full_response = " ".join(all_assistant_texts)
                if full_response:
                    _check_failure(conversation_id, full_response)

                await self._maybe_alert_complexity(conversation_id)

                span.set_status(Status(StatusCode.OK))

            # Why: top-level agent error handler — must not crash the consumer loop.
            except Exception:
                logger.exception("Agent error for %s", conversation_id)
                span.set_status(Status(StatusCode.ERROR))
                sentry_sdk.capture_exception()
                agent_status = "error"
            finally:
                _close_tool_log()
                tool_spans.close_all()
                reset_conversation_id(conv_token)
                cancel_task.cancel()
                # Why: after a cancel+resend the slot may now hold a newer run for this conv;
                # only this run may clear its own state, never clobber the restart (slot is None
                # means cancel already took ownership, or a direct call with no consumer slot).
                slot = self._running.get(conversation_id)
                cancelled = my_task in self._cancelled_runs
                self._cancelled_runs.discard(my_task)
                if slot is my_task or slot is None:
                    # Why: la session du moteur contient la question du tour, quelle que soit l'issue. Sur une
                    # limite, la réponse viendra d'un autre moteur : le repère s'arrête juste avant la
                    # question pour que le prochain rattrapage reparte d'elle.
                    store.set_engine_state(
                        conversation_id,
                        turn.backend,
                        session_id=turn.session_id,
                        seen_through=turn.question_id if limit_reset is None else turn.question_id - 1,
                    )
                    # Why: quand un rejeu suit, libérer ici fermerait le flux SSE avant que le
                    # moteur de secours ait répondu — seule la passe que personne ne reprend libère.
                    if (release or limit_reset is None) and not cancelled:
                        # Why: libérer le créneau avant de baisser needs_response — un envoi accepté entre les
                        # deux serait sinon écarté par le consommateur, qui croirait la conversation déjà prise.
                        self._running.pop(conversation_id, None)
                        flush = False
                        try:
                            r = await get_redis()
                            await r.delete(f"{PREFIX}:running:{conversation_id}")
                            # Why: seule une fin propre envoie la file — erreur, limite, budget, arrêt du processus,
                            # créneau repris ou panne Redis (le tour suivant ne partirait pas) la rendent à la page.
                            flush = completed and agent_status == "ok" and slot is my_task
                        finally:
                            sent = store.end_turn(conversation_id, flush=flush)
                        if sent:
                            # Why: le tour suivant passe par la file Redis, pas par cette tâche — choix du moteur,
                            # rattrapage et équité des créneaux restent ceux de tout tour. Pas de `done` entre les deux.
                            # Il se joue au nom de l'auteur des messages partis, pas de la personne de ce tour-ci.
                            await self.submit(
                                conversation_id, sent[-1].content, [], sent[-1].author_email or user_email
                            )
                            await self.notify(conversation_id, "queue")
                        else:
                            await self.notify_done(conversation_id, turn.question_id)
                if self._cancel_tasks.get(conversation_id) is cancel_task:
                    self._cancel_tasks.pop(conversation_id, None)
                duration_ms = round((time.perf_counter() - agent_start) * 1000, 2)
                logger.info(
                    "agent.run.completed",
                    extra={
                        "session.id": conversation_id,
                        "agent.duration": duration_ms,
                        "agent.tool_calls": tool_call_count,
                        "agent.status": agent_status,
                    },
                )

        return limit_reset, limit_message


def _serialize_tool_event(event, conversation_id: str, user_email: str | None) -> str:
    if event.type == "tool_use" and isinstance(event.content, dict):
        tool_name = event.content.get("tool", "")
        tool_input = event.content.get("input", {})
        category = classify_tool(tool_name, tool_input)
        return json.dumps({**event.content, "category": category})

    if event.type == "tool_result":
        if isinstance(event.content, dict) and "output" in event.content:
            raw_content = event.content["output"]
            if not isinstance(raw_content, str):
                raw_content = str(raw_content)
        elif isinstance(event.content, str):
            raw_content = event.content
        else:
            raw_content = str(event.content)

        api_calls = parse_api_signals(raw_content)
        if api_calls:
            return json.dumps({"output": event.content, "api_calls": api_calls})

    return json.dumps(event.content) if isinstance(event.content, dict) else str(event.content)


def _record_span_usage(usage: dict):
    span = trace.get_current_span()
    if not span.is_recording():
        return
    attrs = {
        "gen_ai.system": "anthropic",
        "gen_ai.usage.input_tokens": usage.get("input_tokens", 0),
        "gen_ai.usage.output_tokens": usage.get("output_tokens", 0),
        "gen_ai.usage.cache_read_tokens": usage.get("cache_read_input_tokens", 0),
        "gen_ai.usage.cache_creation_tokens": usage.get("cache_creation_input_tokens", 0),
    }
    if model := usage.get("model"):
        attrs["gen_ai.request.model"] = model
    span.set_attributes(attrs)


def _log_relay(conversation_id: str, raw_event: dict, backend: str) -> None:
    extra = {"session.id": conversation_id, "agent.backend": backend}
    if raw_event.get("subtype") == "compact_boundary":
        relay = raw_event.get("compact_metadata") or {}
        sizes = {
            "agent.context_before": relay.get("pre_tokens"),
            "agent.context_after": relay.get("post_tokens"),
            "agent.relay_duration": relay.get("duration_ms"),
        }
        logger.info("agent.context.relayed", extra=extra | sizes)
    elif raw_event.get("compact_result") not in (None, "success"):
        logger.warning("agent.context.relay_failed", extra=extra | {"agent.relay_result": raw_event["compact_result"]})


def _record_usage(conversation_id: str, raw_event: dict, run_usage: RunUsage, backend: str) -> None:
    msg = raw_event.get("message") or {}
    usage = msg.get("usage")
    if not usage:
        return
    cli_message_id = msg.get("id")
    if cli_message_id and cli_message_id in run_usage.seen_ids:
        return
    if cli_message_id:
        run_usage.seen_ids.add(cli_message_id)

    model = msg.get("model")
    try:
        store.insert_usage_event(
            conversation_id=conversation_id,
            cli_message_id=cli_message_id,
            timestamp=utcnow(),
            model=model,
            backend=backend,
            usage=usage,
        )
        run_usage.output_total += usage.get("output_tokens", 0) or 0
        if model:
            run_usage.last_model = model
    except Exception:  # Why: usage capture is forensic — never crash the agent stream over a bad event
        logger.exception("Failed to record usage for %s", conversation_id)


def _record_thinking_tail(conversation_id: str, result_usage: dict, run_usage: RunUsage, backend: str) -> None:
    total_output = result_usage.get("output_tokens", 0) or 0
    delta = total_output - run_usage.output_total
    if delta <= 0:
        return
    try:
        store.insert_usage_event(
            conversation_id=conversation_id,
            cli_message_id=None,
            timestamp=utcnow(),
            model=run_usage.last_model,
            backend=backend,
            usage={"output_tokens": delta, "service_tier": result_usage.get("service_tier")},
            kind="thinking",
        )
        run_usage.output_total += delta
    except Exception:  # Why: usage capture is forensic — never crash the agent stream over a bad event
        logger.exception("Failed to record thinking tail for %s", conversation_id)


def _check_failure(conversation_id: str, text: str):
    marker = find_failure_marker(text)
    if not marker:
        return
    snippet = extract_snippet(text, marker)
    conv = store.get_conversation(conversation_id)
    title = conv.title if conv and conv.title else "Sans titre"
    user_id = conv.user_id if conv else None
    url = f"{config.BASE_URL}/explorations/{conversation_id}"
    threading.Thread(
        target=_persist_failure,
        args=(conversation_id, title, marker, snippet, url, user_id),
        daemon=True,
    ).start()


def _persist_failure(conv_id: str, title: str, marker: str, snippet: str, url: str, user_id: str | None):
    try:
        record_failure(conv_id, title, marker, snippet, url, user_id)
    except SQLAlchemyError:
        logger.exception("Échec de la journalisation de l'erreur détectée pour %s", conv_id)


def engines() -> list[str]:
    """Moteur primaire, puis moteur de secours s'il est configuré."""
    return [config.AGENT_BACKEND, *filter(None, [config.AGENT_FALLBACK_BACKEND])]


async def is_limited(backend: str) -> bool:
    r = await get_redis()
    return bool(await r.exists(limit_key(backend)))


async def mark_backend_limited(backend: str, reset_iso: str | None) -> None:
    """Marque un moteur comme bloqué jusqu'à son instant de reprise."""
    if not reset_iso:
        return
    r = await get_redis()
    await r.set(limit_key(backend), "1", exat=int(datetime.fromisoformat(reset_iso).timestamp()))


async def pick_backend() -> str:
    """Moteur à utiliser pour le prochain tour : le secours seulement si le primaire est limité et lui non."""
    primary, *fallback = engines()
    if fallback and await is_limited(primary) and not await is_limited(fallback[0]):
        return fallback[0]
    return primary


def limit_notice(limit_message: str, reset_iso: str | None) -> str:
    """Message de limite montré à l'utilisateur : celui du moteur, ou le constat que tous sont épuisés."""
    if not config.AGENT_FALLBACK_BACKEND or not reset_iso:
        return limit_message
    resume = format_future_date(datetime.fromisoformat(reset_iso))
    return (
        "Le modèle principal et le modèle de secours ont tous deux atteint leur limite d'utilisation. "
        f"L'accès sera rétabli {resume} (heure de Paris). Merci de patienter jusque-là avant de relancer votre demande."
    )


def prepare_turn(conv_id: str, backend: str) -> EngineTurn:
    """Session native du moteur et rattrapage des tours qu'il n'a pas vus, jusqu'à la question du tour."""
    state = store.get_engine_state(conv_id, backend)
    session_id = state["session_id"] or str(uuid.uuid4())
    if state["session_id"]:
        session_sync.download_session(session_id)
    resumable = session_sync.get_session_path(session_id).exists()
    seen = state["seen_through"] if resumable else None
    messages = store.get_messages_since(conv_id, seen or 0)
    questions = [m.id for m in messages if m.type == "user"]

    # Why: une session d'avant le multi-moteurs n'a pas de repère mais contient déjà tout le transcript.
    if resumable and seen is None:
        return EngineTurn(backend, session_id, [], questions[-1])

    if state["session_id"] and not resumable:
        logger.warning("Session file %s missing for %s — falling back to full history", session_id, conv_id)
        sentry_sdk.capture_message(
            f"Resume unavailable for conversation {conv_id}; using history fallback", level="warning"
        )

    # Why: ce qui suit la dernière question vue (sa réponse, « Interrompu », les alertes) est déjà dans la
    # session ou n'est que du bruit — le rattrapage part de la question suivante, et s'arrête avant celle
    # du tour, qui arrive comme prompt.
    history = build_catchup([m for m in messages if questions[0] <= m.id < questions[-1]])
    if history and not resumable:
        # Why: amorcer une session envoie le transcript au moteur — donc à un tiers quand c'est le secours.
        # Les plafonds du rattrapage bornent cet égress, et sa taille est tracée.
        logger.warning(
            "agent.session.bootstrap",
            extra={
                "session.id": conv_id,
                "agent.bootstrap_messages": len(history),
                "agent.bootstrap_chars": sum(len(h["content"]) for h in history),
            },
        )
    return EngineTurn(backend, session_id, history, questions[-1])


runner = TaskRunner()
