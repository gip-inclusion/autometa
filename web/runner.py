"""Task runner: each worker takes the turns the store hands out and plays them.

The `turns` table says which turn runs, on which worker and in whose name. Redis only carries signals
(pub/sub to the pages and to the worker of a stopped turn, the `done` marker) and the engines' limit keys:
losing it loses no turn.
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
from redis.exceptions import RedisError
from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError

from lib.api_signals import parse_api_signals
from lib.failure_detection import extract_snippet, find_failure_marker, record_failure
from lib.tool_taxonomy import classify_tool
from web.catchup import build_catchup
from web.engine_limits import claude_usage, limit_key
from web.stores.turns import (
    BUDGET,
    CLEAN,
    EMPTY,
    FAILED,
    LIMIT,
    LOST,
    MEMORY,
    REFUSED,
    SHUTDOWN,
    STOPPED,
    UNEXPECTED_ERROR,
    Turn,
)

from . import changes, complexity, config, memory_guard, memory_introspect, session_sync, uploads
from .agents import get_agent
from .alerts import notify_alert_channel
from .database import store
from .db import get_engine
from .helpers import format_future_date, sanitize_for_log, utcnow
from .otel import SpanStack, extract_trace_context, inject_trace_headers
from .redis_conn import get_redis
from .request_context import reset_conversation_id, set_conversation_id
from .sentry import set_user_context

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)

PREFIX = "autometa"

BUSY_MODEL_NOTICE = (
    "L'usage de Claude est élevé : cette conversation utilise Sonnet, un modèle plus léger. "
    "Vérifiez les chiffres importants."
)
REROUTED_BUSY_MODEL_NOTICE = (
    "La limite d'usage de Claude est atteinte : un modèle de secours répond en attendant, puis cette conversation "
    "utilisera Sonnet, un modèle plus léger. Vérifiez les chiffres importants."
)


def schema_ready() -> bool:
    """False on a fresh DB whose migrations haven't run yet (first deploy, review apps)."""
    # Why: Scalingo boots the container before the postdeploy migration runs, so the runner
    # must tolerate a not-yet-created schema instead of crashing the boot.
    return inspect(get_engine()).has_table("turns")


@dataclass
class EngineTurn:
    """Ce qu'un moteur reçoit pour un tour : sa session native et les tours d'autres moteurs qu'il a manqués."""

    backend: str
    session_id: str
    history: list[dict]
    question_id: int
    model: str | None = None
    # Ce que la session reprise sait déjà du jour et des personnes (web/changes.py) ; None quand elle est neuve.
    told: dict | None = None


@dataclass
class RunUsage:
    seen_ids: set[str] = field(default_factory=set)
    output_total: int = 0
    last_model: str | None = None


@dataclass
class Running:
    """Un tour que ce processus joue ; `revoked` dès qu'il lui a été repris (Arrêter, tour clos par un autre)."""

    turn: Turn
    task: asyncio.Task | None = None
    revoked: bool = False


@dataclass
class StreamEnd:
    """Comment le flux d'un moteur a fini : allé au bout, sans erreur, avec une réponse, et la limite atteinte."""

    completed: bool
    status: str
    limit_reset: str | None = None
    limit_message: str | None = None
    answered: bool = True
    note: str | None = None
    memory_killed: bool = False


def turn_outcome(end: StreamEnd) -> str:
    """Comment un tour a fini, d'après la fin du flux de son moteur ; seule une fin propre fait partir la file."""
    if end.limit_reset is not None:
        return LIMIT
    if end.memory_killed:
        return MEMORY
    if end.status != "ok":
        return FAILED
    # Why: le budget d'outils sort du flux avant sa fin — un tour arrêté là n'est pas fini.
    if not end.completed:
        return BUDGET
    return CLEAN if end.answered else EMPTY


async def woken(event: asyncio.Event, timeout: float) -> bool:
    """Attend au plus `timeout` secondes qu'on réveille ; vrai si on l'a fait."""
    try:
        await asyncio.wait_for(event.wait(), timeout)
    except TimeoutError:
        return False
    return True


class TaskRunner:
    def __init__(self):
        # Why: ces tâches ne sont que les mains de ce processus. Qu'un tour tourne, et pour qui, c'est la base qui le dit.
        self._running: dict[int, Running] = {}
        self._worker_id = uuid.uuid4().hex[:12]
        self._wake = asyncio.Event()
        self._serving: asyncio.Task | None = None
        self._taking: asyncio.Future | None = None
        self._memory_guard_task: asyncio.Task | None = None

    async def startup(self):
        # Why: un nom de moteur invalide doit faire échouer le déploiement, pas chaque tour — sinon
        # la faute ne se révèle qu'au premier reroutage, en plein incident, conversation par conversation.
        if config.AGENT_FALLBACK_BACKEND == config.AGENT_BACKEND:
            raise ValueError("AGENT_FALLBACK_BACKEND doit différer d'AGENT_BACKEND")
        for name in engines():
            get_agent(name)
        self._serving = asyncio.create_task(self._serve())
        self._memory_guard_task = asyncio.create_task(memory_guard.watch([get_agent(name) for name in engines()]))
        logger.info(
            "Task runner started (worker=%s, max_concurrent=%s)",
            self._worker_id,
            config.MAX_CONCURRENT_AGENTS,
        )

    async def _serve(self):
        while not await self._schema_ready():
            await asyncio.sleep(5)
        await asyncio.gather(self._consumer_loop(), self._heartbeat_loop(), self._sweep_loop(), self._revocation_loop())

    async def _schema_ready(self) -> bool:
        try:
            ready = await asyncio.to_thread(schema_ready)
        except SQLAlchemyError:
            logger.exception("Database unreachable at startup; the runner waits")
            return False
        if not ready:
            logger.warning("Schema not migrated yet (no turns table); the runner waits")
        return ready

    async def shutdown(self):
        for background in (self._serving, self._memory_guard_task):
            if background:
                background.cancel()
        tasks = [running.task for running in self._running.values() if running.task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Why: une tâche annulée avant son premier pas ne passe pas par `_finish`, qui retire son tour d'ici en
        # premier ; un tour resté ici n'a donc jamais commencé. L'arrêt n'interrompt pas non plus une prise déjà
        # partie dans son thread. Ces tours, que ce processus ne jouera pas, redeviennent prêts pour celui qui suit.
        unplayed = list(self._running)
        if self._taking:
            (taken,) = await asyncio.gather(self._taking, return_exceptions=True)
            unplayed += [taken.id] if isinstance(taken, Turn) else []
        for turn_id in unplayed:
            await asyncio.to_thread(store.hand_back, turn_id)
        logger.info("Task runner stopped")

    def wake(self) -> None:
        """Dit au consommateur qu'un tour est peut-être à prendre, sans attendre son prochain passage."""
        self._wake.set()

    async def submit(self, conv_id: str, question_id: int, prompt: str) -> bool:
        """Donne sa demande au tour ouvert pour cette question : il est prêt à jouer ; faux s'il n'attend plus."""
        try:
            # Why: a prior cancel/run leaves done:{conv} (TTL 600s); clear it so the new run's
            # SSE stream doesn't see is_done()=True and close immediately.
            await (await get_redis()).delete(f"{PREFIX}:done:{conv_id}")
        except (RedisError, OSError) as error:
            logger.warning("done marker of %s not cleared: %s", sanitize_for_log(conv_id), error)
        submitted = await asyncio.to_thread(store.submit_turn, conv_id, question_id, prompt, inject_trace_headers())
        if not submitted:
            # Why: Arrêter est passé entre l'ouverture du tour et sa demande ; il n'y a plus rien à jouer.
            logger.info(
                "Turn of question %s in %s closed before its prompt arrived", question_id, sanitize_for_log(conv_id)
            )
        self.wake()
        return submitted

    async def cancel(self, conv_id: str, question_id: int | None = None) -> bool:
        """Arrête le tour en cours, ou seulement celui de `question_id` ; faux si ce tour-là n'est plus en cours."""
        last = await asyncio.to_thread(store.last_user_message_id, conv_id)
        # Why: la tâche qui joue ici ce tour cesse d'écrire avant que « Interrompu » soit posé, pas après. Elle ne
        # peut être que le tour visé, ou un tour déjà clos ailleurs, qui n'a plus rien à écrire non plus. Une tâche
        # déjà reprise ne compte pas : cet Arrêter-ci n'arrête rien.
        local = [
            running
            for running in self._running.values()
            if running.turn.conversation_id == conv_id
            and question_id in (None, running.turn.question_id)
            and not running.revoked
        ]
        for running in local:
            running.revoked = True
        # Why: la base libère la conversation, rend la file et écrit « Interrompu » d'un seul geste, avant les
        # jusqu'à 5 s de l'arrêt des moteurs : un renvoi est accepté aussitôt, et le tour arrêté, clos ici, ne
        # pourra plus rien clore ni faire partir à sa fin.
        closed = await asyncio.to_thread(
            store.close_turn, conv_id, STOPPED, note="*Interrompu.*", question_id=question_id
        )
        if closed is None and question_id is not None:
            # Why: le tour visé a déjà fini ; celui qui l'a suivi tourne, ses pages gardent leur flux. Joué ici, il a
            # pu se clore lui-même, « Interrompu », avant cette clôture : il est bien arrêté.
            return bool(local)
        await self.notify_done(conv_id, last)
        if closed:
            await self._take_back(conv_id, closed.turn_id)
        return True

    async def _take_back(self, conv_id: str, turn_id: int | None) -> None:
        """Reprend un tour à la tâche qui le joue : ici aussitôt, dans un autre processus par un signal Redis."""
        running = self._running.get(turn_id)
        if running:
            await self._revoke(running)
            return
        # Why: un tour sans ligne est joué par l'ancien code, le temps d'un déploiement ; il n'écoute que `cancel:`.
        channel, signal = (f"{PREFIX}:revoked", turn_id) if turn_id else (f"{PREFIX}:cancel:{conv_id}", "1")
        try:
            await (await get_redis()).publish(channel, signal)
        except (RedisError, OSError) as error:
            logger.warning("revocation of turn %s not published, the heartbeat carries it: %s", turn_id, error)

    async def _revocation_loop(self):
        while True:
            try:
                pubsub = (await get_redis()).pubsub()
                try:
                    await pubsub.subscribe(f"{PREFIX}:revoked")
                    while True:
                        # Why: un délai explicite rend None au silence, là où une lecture sans délai lèverait.
                        signal = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
                        running = self._running.get(int(signal["data"])) if signal else None
                        if running:
                            await self._revoke(running)
                finally:
                    await pubsub.aclose()
            except (RedisError, OSError) as error:
                # Why: sans Redis, un tour clos ailleurs est repris au battement suivant, 2 s au plus.
                logger.warning("revocation signals unavailable: %s", error)
            except Exception:
                # Why: une erreur imprévue ne doit jamais tuer l'écoute en silence dans `gather` (mort silencieuse
                # du consommateur, 2026-06-12) ; elle se réabonne.
                logger.exception("revocation listener failed")
            await asyncio.sleep(2)

    async def _revoke(self, running: Running) -> None:
        """Reprend son tour à une tâche de ce processus : elle n'écrit plus, et ses moteurs s'arrêtent."""
        running.revoked = True
        await self._cancel_all_backends(running.turn.conversation_id)

    async def _cancel_all_backends(self, conv_id: str) -> None:
        for name in engines():
            await get_agent(name).cancel(conv_id)

    async def notify(self, conv_id: str, event: str = "update"):
        # Why: un signal perdu ne perd rien — les pages relisent les messages à leur sondage de secours, et l'état
        # du tour dans la base quand leur flux se rouvre (5 min au plus). Redis en panne ne doit donc ni faire
        # échouer un tour ni refuser un message que la base a déjà pris.
        try:
            r = await get_redis()
            await r.publish(f"{PREFIX}:conv:{conv_id}", event)
        except (RedisError, OSError) as error:
            logger.warning("signal %s of %s not published: %s", event, sanitize_for_log(conv_id), error)

    async def notify_done(self, conv_id: str, question_id: int):
        try:
            r = await get_redis()
            await r.set(f"{PREFIX}:done:{conv_id}", str(question_id), ex=600)
            await r.publish(f"{PREFIX}:conv:{conv_id}", f"done:{question_id}")
        except (RedisError, OSError) as error:
            logger.warning("end of question %s of %s not published: %s", question_id, sanitize_for_log(conv_id), error)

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

    def has_room(self) -> bool:
        """Vrai si un tour de plus peut partir : sous le plafond et, si un autre joue déjà, avec assez de mémoire."""
        if len(self._running) >= config.MAX_CONCURRENT_AGENTS:
            return False
        pressure = memory_introspect.container_pressure() if self._running else None
        if pressure is None:
            return True
        used, limit = pressure
        guard = limit * config.MEMORY_GUARD_THRESHOLD
        # Why: quatre tours partent ensemble dès 2 Gio, quoi que pèse le processus web, comme avec les quatre places
        # fixes que la mémoire remplace ; un de plus n'attend que si les 230 Mio que prend un agent à son démarrage
        # menaient au seuil où le garde-fou tue le plus gros, donc le tour d'une autre personne.
        if len(self._running) < 4 and limit > 1536 * memory_guard.MIB:
            return used + 230 * memory_guard.MIB < guard
        # Why: un agent prend jusqu'à 380 Mio (mesuré le 25/12/2026), par à-coups : son démarrage, puis chaque outil
        # qu'il lance. Un tour garde donc la part que son agent n'occupe pas encore ; toute, si son moteur n'a pas de
        # processus (en préparation, passage au secours, CLI relancé), sinon des agents légers grossiraient ensemble
        # jusqu'au seuil où le garde-fou en tue un.
        agent = 380 * memory_guard.MIB
        taken = {conv: size for size, _, conv in memory_guard.agents([get_agent(name) for name in engines()])}
        playing = [running.turn.conversation_id for running in self._running.values()]
        expected = used + sum(max(0, agent - taken.get(conv, 0)) for conv in playing)
        return expected < limit * 0.70 and expected + agent < guard

    async def _consumer_loop(self):
        self._wake = asyncio.Event()
        while True:
            try:
                self._wake.clear()
                turn = None
                if self.has_room():
                    # Why: un tour arrêté peut mettre quelques secondes à lâcher son moteur ; le tour suivant de
                    # la même conversation attend ici qu'il l'ait fait, pour ne jamais en avoir deux à la fois.
                    busy = [running.turn.conversation_id for running in self._running.values()]
                    self._taking = asyncio.ensure_future(asyncio.to_thread(store.take_turn, self._worker_id, busy))
                    turn = await asyncio.shield(self._taking)
                    self._taking = None
                if turn is None:
                    # Why: réveillé par un envoi ou un créneau libéré dans ce processus ; le sondage prend les
                    # tours ouverts ailleurs (autre processus, suivi Slack, tour rendu par un processus mort).
                    await woken(self._wake, 0.5)
                    continue
                running = Running(turn)
                self._running[turn.id] = running
                # Why: l'auteur d'un tour qui attendait son créneau a pu perdre le droit d'écrire ; son tour se clôt
                # sans se jouer, et la file passe à la personne suivante.
                refusal = "*Non envoyé : son auteur ne peut plus écrire dans cette conversation.*"
                play = self._finish(running, REFUSED, refusal) if turn.refused else self._run_turn(running)
                running.task = asyncio.create_task(play)
            except Exception:
                # Why: one bad pass (DB blip) must never kill the loop and strand every future
                # conversation (silent consumer death, 2026-06-12 outage).
                logger.exception("consumer loop failed")
                await asyncio.sleep(0.5)

    async def _heartbeat_loop(self):
        while True:
            try:
                mine = list(self._running)
                alive = await asyncio.to_thread(store.beat, mine)
                # Why: le tour a été clos ailleurs (Arrêter dont le signal s'est perdu, balayage) : la tâche qui le
                # joue encore ici s'arrête d'écrire. Un tour déjà repris y repasse tant que sa tâche vit : Arrêter a pu
                # tomber avant que son moteur démarre, sans rien trouver à arrêter. Les moteurs s'arrêtent ensemble :
                # un à un, jusqu'à 5 s chacun, ils retarderaient le battement au-delà des 30 s du balayage.
                taken_back = [self._running[turn_id] for turn_id in set(mine) - alive if turn_id in self._running]
                await asyncio.gather(*(self._revoke(running) for running in taken_back))
            except Exception:
                # Why: a DB blip must not kill the heartbeat — the sweep of every worker relies on it.
                logger.exception("heartbeat loop iteration failed")
            await asyncio.sleep(2)

    async def _sweep_loop(self):
        while True:
            try:
                # Why: un tour muet depuis 30 s (15 battements manqués) n'a plus de processus ; un tour ouvert
                # depuis 60 s sans demande non plus (elle arrive en 5 s au plus) ; un tour d'avant la table, sans
                # ligne, dès que plus aucun processus de l'ancien code ne le joue. Les tours de ce processus-ci ne
                # sont jamais perdus pour lui.
                lost = await asyncio.to_thread(store.lost_turns, list(self._running), 30, 60, 30)
                for conv_id, turn_id, status in lost:
                    if turn_id is None and await played_by_old_code(conv_id):
                        continue
                    await self._release(conv_id, turn_id, status)
            except Exception:
                # Why: a sweep glitch (DB blip) must never kill the loop it runs in.
                logger.exception("lost-turn sweep failed")
            await asyncio.sleep(10)

    async def _release(self, conv_id: str, turn_id: int | None, status: str | None) -> None:
        """Rend une conversation dont plus personne ne joue le tour : la file revient, le fil le dit, le flux se ferme."""
        question_id = await asyncio.to_thread(store.last_user_message_id, conv_id)
        # Why: un tour ouvert sans sa demande n'a jamais commencé : son processus est mort avant de la donner, ou elle
        # a tardé plus d'une minute (Slack lent). Rien ne dit qu'un serveur a redémarré.
        notes = {
            "running": "*Interrompu (redémarrage serveur).*",
            "opening": "*Interrompu (la demande n'est pas partie).*",
        }
        note = notes.get(status, "*Interrompu (tâche bloquée).*")
        if await asyncio.to_thread(store.close_turn, conv_id, LOST, turn_id, note, untracked=turn_id is None):
            logger.warning("Released lost turn %s of conversation %s", turn_id, conv_id)
            await self.notify_done(conv_id, question_id)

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

    def _complexity_note(self, conv_id: str) -> str | None:
        """L'alerte à écrire sous une réponse si la conversation vient de se révéler complexe, une seule fois."""
        # Why: best-effort suggestion — a failure here must never turn a successful turn into an error.
        try:
            conv = store.get_conversation(conv_id, include_messages=True)
            if not conv or complexity.already_alerted(conv.messages):
                return None
            reasons = complexity.evaluate(conv.messages)
            if not reasons:
                return None
            logger.info("Conversation %s jugée complexe (%s)", conv_id, ", ".join(reasons))
            return complexity.ALERT_MESSAGE
        except Exception:
            logger.exception("complexity alert failed (conv=%s)", conv_id)
            return None

    async def _run_turn(self, running: Running):
        turn = running.turn
        conversation_id = turn.conversation_id
        fallback = config.AGENT_FALLBACK_BACKEND
        outcome, note = FAILED, UNEXPECTED_ERROR

        try:
            # Why: le disque des serveurs est vidé à chaque redémarrage, et l'agent lit les pièces jointes par leur chemin ;
            # ici, dans la tâche de la conversation, un téléchargement lent ne retient pas la boucle qui sert tout le monde.
            await asyncio.to_thread(uploads.restore_conversation_files, conversation_id)
            engine = await asyncio.to_thread(prepare_turn, conversation_id, await pick_backend(), turn.question_id)
            may_reroute = bool(fallback) and engine.backend != fallback and not await is_limited(fallback)
            if await asyncio.to_thread(open_on_busy_model, conversation_id, engine):
                await self.notify(conversation_id)
            # Why: Arrêter a pu clore le tour pendant sa préparation ; son moteur ne démarre alors pas.
            if running.revoked:
                return
            end = await self._stream_turn(running, engine, final=not may_reroute)

            if end.limit_reset is not None and may_reroute:
                outcome, note = LIMIT, end.limit_message
                # Why: un reroutage est un événement d'exploitation, pas une trace de debug — c'est
                # le seul signal qui dit à l'opérateur combien de conversations partent au secours.
                logger.warning(
                    "agent.backend.rerouted",
                    extra={
                        "session.id": conversation_id,
                        "agent.backend_from": engine.backend,
                        "agent.backend_to": fallback,
                        "agent.limit_reset": end.limit_reset,
                    },
                )
                # Why: avant le contrôle d'Arrêter — un tour arrêté ici a bien atteint la limite, et le suivant ira au secours.
                if engine.model:
                    await asyncio.to_thread(
                        store.rewrite_model_notice, conversation_id, turn.question_id, REROUTED_BUSY_MODEL_NOTICE
                    )
                engine = await asyncio.to_thread(prepare_turn, conversation_id, fallback, turn.question_id)
                # Why: gate strict — Arrêter a déjà clos le tour et affiché « Interrompu » ; rejouer ici
                # streamerait une réponse dans un tour abandonné.
                if running.revoked:
                    return
                end = await self._stream_turn(running, engine, final=True)
            outcome, note = turn_outcome(end), end.note
            if outcome == EMPTY:
                # Why: le skill save_report écrit la carte du rapport dans le fil pendant le tour ; livré sans phrase
                # de conclusion, un rapport est une réponse.
                written = await asyncio.to_thread(store.get_message_kinds, conversation_id)
                if any(kind == "report" and message_id > turn.question_id for message_id, kind in written):
                    outcome = CLEAN
            if outcome == EMPTY:
                note = "*L'agent a terminé sans écrire de réponse.*"
            elif outcome in (CLEAN, BUDGET):
                note = "\n\n".join(filter(None, (note, self._complexity_note(conversation_id)))) or None
        except asyncio.CancelledError:
            outcome, note = SHUTDOWN, "*Interrompu (redémarrage serveur).*"
            raise
        except Exception:
            # Why: quoi qu'il arrive hors du flux (pièces jointes, session, nom de moteur, préparation du secours),
            # le tour se clôt dans le `finally` : la conversation ne reste jamais en cours sans personne.
            logger.exception("Agent task failed outside the stream for %s", conversation_id)
            sentry_sdk.capture_exception()
        finally:
            await self._finish(running, outcome, note)

    async def _finish(self, running: Running, outcome: str, note: str | None) -> None:
        """Clôt le tour dans la base, qui dit quoi faire ensuite : enchaîner le tour qu'elle a ouvert, ou finir."""
        turn = running.turn
        # Why: un tour repris se clôt « Interrompu », quelle que soit la façon dont sa tâche en est sortie : sa clôture
        # peut passer avant celle d'Arrêter, ou rester la seule si celle-ci échoue. La première des deux écrit la note.
        if running.revoked:
            outcome, note = STOPPED, "*Interrompu.*"
        # Why: sortir d'abord de ce que joue ce processus — le tour que la clôture peut ouvrir dans la même
        # conversation est alors prenable aussitôt, et un tour que la base n'a pas pu clore cesse de battre.
        self._running.pop(turn.id, None)
        try:
            closed = await asyncio.to_thread(store.close_turn, turn.conversation_id, outcome, turn.id, note)
            if closed is None:
                # Why: clos par un autre (Arrêter, balayage), le tour retenait le suivant de sa conversation tant
                # que son moteur vivait ; il vient de finir. Son signal de fin est déjà parti : le répéter
                # fermerait le flux d'un tour ouvert depuis sur la même question (relance).
                await asyncio.to_thread(store.release_turn, turn.id)
                return
        except SQLAlchemyError:
            # Why: base injoignable — le tour reste ouvert mais muet ; le balayage le rendra dans la minute.
            logger.exception("Turn %s of %s not closed; the sweep will release it", turn.id, turn.conversation_id)
            return
        finally:
            self.wake()
        if closed.next:
            # Why: pas de `done` entre deux tours enchaînés — le flux des pages reste ouvert.
            await self.notify(turn.conversation_id, "queue")
        else:
            await self.notify_done(turn.conversation_id, turn.question_id)

    async def _stream_turn(self, running: Running, turn: EngineTurn, final: bool) -> StreamEnd:
        conversation_id = running.turn.conversation_id
        user_email = running.turn.user
        prompt, knows = await asyncio.to_thread(
            changes.prompt, conversation_id, user_email, turn.told, running.turn.prompt
        )
        taken = compacted = False
        backend = get_agent(turn.backend)
        parent_ctx = extract_trace_context(running.turn.trace_headers or {})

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
        notes: list[str] = []
        memory_killed = False
        completed = False
        summarised = False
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

            stream = backend.send_message(
                conversation_id=conversation_id,
                message=prompt,
                history=turn.history,
                session_id=turn.session_id,
                user_email=user_email,
                model=turn.model,
            )
            try:
                async for event in stream:
                    subtype = event.raw.get("subtype")
                    # Why: un moteur qui n'a pas démarré ne rend qu'une erreur ; « init » est son premier signe de vie.
                    taken = taken or subtype == "init" or event.type in ("assistant", "tool_use", "tool_result")
                    compacted = compacted or subtype == "compact_boundary"
                    # Why: le tour a été repris à cette tâche (Arrêter, tour clos ailleurs) : plus rien ne s'écrit.
                    if running.revoked:
                        break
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
                                notes.append(
                                    f"*Budget de {config.MAX_TOOL_CALLS} appels d'outils dépassé "
                                    "— arrêt automatique. Relancez avec une question plus ciblée.*"
                                )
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
                        # Why: un /compact demandé par la personne ne rend aucun texte ; il a pourtant fait son travail.
                        if (event.raw.get("compact_metadata") or {}).get("trigger") == "manual":
                            summarised = True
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
                        # nominal toutes les conversations sont reroutées — la garder sous `final`
                        # revient à ne jamais prévenir que le moteur primaire est épuisé.
                        await self._alert_usage_limit_once(limit_reset)
                        if final:
                            store.add_message(conversation_id, "limit", limit_notice(limit_message, limit_reset))
                            await self.notify(conversation_id)

                    elif event.type == "error":
                        said = f"*Une erreur est survenue côté agent : {str(event.content)[:500]}*"
                        if said not in notes:
                            notes.append(said)
                        memory_killed = memory_killed or event.raw.get("memory_kill") is not None
                        agent_status = "error"

                    # Why: raw holds the full CLI JSON event — can be MBs for tool results
                    event.raw = {}
                else:
                    # Why: le budget d'outils et la reprise du tour sortent par `break` — le flux n'est pas allé au bout.
                    completed = True

                if assistant_text_parts:
                    all_assistant_texts.extend(assistant_text_parts)

                full_response = " ".join(all_assistant_texts)
                if full_response:
                    _check_failure(conversation_id, full_response)

                span.set_status(Status(StatusCode.OK))

            # Why: top-level agent error handler — the turn ends as failed, its task never crashes.
            except Exception:
                logger.exception("Agent error for %s", conversation_id)
                span.set_status(Status(StatusCode.ERROR))
                sentry_sdk.capture_exception()
                agent_status, notes = "error", notes or [UNEXPECTED_ERROR]
            finally:
                try:
                    _close_tool_log()
                    tool_spans.close_all()
                    reset_conversation_id(conv_token)
                    # Why: la session du moteur contient la question du tour, quelle que soit l'issue. Sur une
                    # limite, la réponse viendra d'un autre moteur : le repère s'arrête juste avant la
                    # question pour que le prochain rattrapage reparte d'elle.
                    told = knows if taken else turn.told or {}
                    if limit_reset is not None:
                        # Why: sa question est restée sans réponse ; le prochain message doit redire qui écrit.
                        told = changes.without_writer(told)
                    store.set_engine_state(
                        conversation_id,
                        turn.backend,
                        session_id=turn.session_id,
                        seen_through=turn.question_id if limit_reset is None else turn.question_id - 1,
                        # Why: un résumé ne garde pas sûrement les notes reçues ; la session est à informer de nouveau.
                        told={} if compacted else told,
                    )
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
                finally:
                    # Why: sortir du flux par `break` ou par une exception ne ferme pas le moteur ; c'est sa fermeture
                    # qui arrête son processus et dépose sa session. Elle se fait ici, avant que le tour se dise fini,
                    # pour que le tour suivant de la conversation ne démarre jamais sous ce rangement.
                    await stream.aclose()

        answered = summarised or bool("".join(all_assistant_texts).strip())
        note = "\n\n".join(notes) or None
        return StreamEnd(completed, agent_status, limit_reset, limit_message, answered, note, memory_killed)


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
    try:
        r = await get_redis()
        return bool(await r.exists(limit_key(backend)))
    except (RedisError, OSError) as error:
        # Why: Redis en panne ne doit pas arrêter les tours ; sans sa clé, le moteur est tenu pour disponible.
        logger.warning("limit key of %s unreadable, engine assumed available: %s", backend, error)
        return False


async def played_by_old_code(conv_id: str) -> bool:
    """Vrai si un processus d'avant la table `turns`, toujours en vie, joue cette conversation."""
    # Why: au déploiement, l'ancien code sert encore le temps que le nouveau démarre. Ses tours n'ont pas de ligne ;
    # il les disait par ces clés, `running:` posée par la conversation qu'il joue, `worker:` tant qu'il bat (30 s).
    try:
        r = await get_redis()
        worker = await r.get(f"{PREFIX}:running:{conv_id}")
        return bool(worker) and bool(await r.exists(f"{PREFIX}:worker:{worker}"))
    except (RedisError, OSError) as error:
        logger.warning("old-code keys unreadable, conversation released: %s", error)
        return False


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


def prepare_turn(conv_id: str, backend: str, question_id: int) -> EngineTurn:
    """Session native du moteur et rattrapage des tours qu'il n'a pas vus, jusqu'à la question du tour."""
    state = store.get_engine_state(conv_id, backend)
    session_id = state["session_id"] or str(uuid.uuid4())
    if state["session_id"]:
        session_sync.download_session(session_id)
    resumable = session_sync.get_session_path(session_id).exists()
    seen = state["seen_through"] if resumable else None
    told = (state["told"] or {}) if resumable else None
    # Why: une question posée après celle du tour (un renvoi après Arrêter) n'est pas la sienne.
    messages = [m for m in store.get_messages_since(conv_id, seen or 0) if m.id <= question_id]

    # Why: une session d'avant le multi-moteurs n'a pas de repère mais contient déjà tout le transcript.
    if resumable and seen is None:
        return EngineTurn(backend, session_id, [], question_id, state["model"], told)

    if state["session_id"] and not resumable:
        logger.warning("Session file %s missing for %s — falling back to full history", session_id, conv_id)
        sentry_sdk.capture_message(
            f"Resume unavailable for conversation {conv_id}; using history fallback", level="warning"
        )

    # Why: ce qui suit la dernière question vue (sa réponse, « Interrompu », les alertes) est déjà dans la
    # session ou n'est que du bruit — le rattrapage part de la question suivante, et s'arrête avant celle
    # du tour, qui arrive comme prompt. Une session qui a déjà vu cette question (relance) n'a rien à rattraper.
    start = min((m.id for m in messages if m.type == "user"), default=question_id)
    history = build_catchup([m for m in messages if start <= m.id < question_id])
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
    return EngineTurn(backend, session_id, history, question_id, state["model"], told)


def open_on_busy_model(conv_id: str, engine: EngineTurn) -> int | None:
    """Démarre une conversation neuve sur Sonnet quand l'usage de Claude est haut ; rend l'avis qui le dit dans le fil."""
    if engine.backend != "cli" or not claude_usage().opens_on_busy_model:
        return None
    # Why: écrit avant le premier tour — une conversation reprise après un redémarrage garde son modèle.
    notice_id = store.open_on_model(
        conv_id, engine.backend, "sonnet", engine.session_id, engine.question_id, BUSY_MODEL_NOTICE
    )
    if notice_id:
        engine.model = "sonnet"
    return notice_id


runner = TaskRunner()
