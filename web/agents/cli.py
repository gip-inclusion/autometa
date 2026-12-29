"""CLI backend - spawns claude CLI process."""

import asyncio
import contextlib
import json
import logging
import os
import re
import shlex
import shutil
import signal
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import AsyncIterator

import sentry_sdk
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from sqlalchemy.exc import SQLAlchemyError

from web import config, engine_limits, memories, memory_introspect, process_tree, session_sync
from web.database import store
from web.helpers import UUID_CONV_ID, format_future_date, validate_conv_id

from .base import AgentBackend, AgentMessage, build_system_prompt

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)

# Le temps laissé au CLI pour sortir après SIGTERM, puis à sa sortie d'erreur pour se fermer.
STOP_GRACE_SECONDS = 5.0

# Le CLI émet les erreurs API Anthropic comme texte assistant « API Error: <status> {json} » sur stdout.
# On retente sur 429 (rate limit) et 5xx (dont 529 overloaded). On matche aussi le `error.type` du corps
# JSON : redondant avec le status mais aligné sur la taxonomie documentée d'Anthropic, qui peut survivre à
# un changement de format du status (les deux surfaces restent couplées au texte stdout du CLI).
_TRANSIENT_STATUS_RE = re.compile(r"API Error:\s*(429|5\d\d)\b")
_TRANSIENT_TYPE_RE = re.compile(r'"type"\s*:\s*"(overloaded_error|api_error|rate_limit_error)"')


# Why: un nom de 8 caractères ne suffit pas à reconnaître une conversation (`datasets` en a la forme) ; le ménage
# n'efface un dossier au nom court que s'il porte cette marque, déposée par Autometa.
WORKDIR_MARK = ".autometa-conversation"


def conversation_workdir(conversation_id: str) -> Path | None:
    """Le dossier de travail d'une vraie conversation, créé au besoin et marqué comme tel."""
    # Why: la forme stricte d'un identifiant écarte `../` et les noms d'appels qui ne sont pas des conversations.
    if not validate_conv_id(conversation_id):
        return None
    workdir = config.WORKDIR_ROOT / conversation_id
    workdir.mkdir(mode=0o700, exist_ok=True)
    # Why: `mode` ne vaut qu'à la création ; un dossier déjà créé par l'agent (`mkdir -p`) resterait en 755.
    workdir.chmod(0o700)
    # Why: l'agent peut remplacer la marque par un lien, un dossier ou un tube ; on ne suit ni n'attend rien, et une
    # marque manquée ne fait que soustraire le dossier au ménage, jamais échouer le tour.
    try:
        os.close(os.open(workdir / WORKDIR_MARK, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600))
    except OSError as error:
        logger.warning("Dossier de travail %s non marqué : %s", conversation_id, error)
    # Why: l'âge du ménage se lit sur la date du dossier, que l'écriture dans un sous-dossier ne change pas.
    os.utime(workdir)
    return workdir


def prune_workdirs(now: float) -> None:
    """Efface les dossiers de travail de conversation restés une semaine sans changement."""
    for path in config.WORKDIR_ROOT.iterdir():
        # Why: un nom en UUID suffit, les dossiers d'avant la marque n'en ont pas ; un lien à la place de la marque n'en
        # est pas une.
        if not (
            UUID_CONV_ID.fullmatch(path.name)
            or validate_conv_id(path.name)
            and (path / WORKDIR_MARK).is_file(follow_symlinks=False)
        ):
            continue
        # Why: renommé avant d'être effacé — une conversation qui reprend pendant l'effacement, lent avec des clones
        # GitHub, recrée un dossier neuf au lieu de perdre le sien en cours de route.
        doomed = path.with_name(f"{path.name}.prune-{os.getpid()}")
        try:
            if not path.is_dir() or now - path.stat().st_mtime < 7 * 24 * 3600:
                continue
            path.rename(doomed)
        except FileNotFoundError:
            logger.debug("Dossier de travail déjà effacé : %s", path.name)
            continue
        shutil.rmtree(doomed, ignore_errors=True)


API_DOWN_MESSAGE = (
    "L'API Anthropic est momentanément indisponible. "
    "Cliquez sur ce lien pour plus d'informations : https://status.claude.com"
)


def transient_api_error(text: str) -> str | None:
    """Retourne le fragment d'erreur si le texte signale une erreur API Anthropic transitoire."""
    match = _TRANSIENT_STATUS_RE.search(text) or _TRANSIENT_TYPE_RE.search(text)
    return match.group(0) if match else None


# Le CLI affiche la limite d'abonnement en clair comme message assistant :
# « You've hit your limit · resets 5pm (UTC) ». Ce n'est ni un 429 ni un type d'erreur API — on la
# classe à part pour afficher l'heure de reprise au lieu d'un « Process exited with code 1 ». L'heure
# est toujours en UTC dans le texte du CLI.
# Why: motif ancré aux deux bouts — le message classé « limite » est retiré du flux, donc un message
# qui ne fait que *citer* la phrase (l'agent qui relit un log, ou qui parle de cette fonctionnalité)
# doit rester du texte normal. Un préfixe court est toléré, du texte après ne l'est pas. L'intérieur
# est large parce que la formulation appartient à Anthropic : « reached »/« exceeded », « usage
# limit », « resets at », 24 h et « UTC » sans parenthèses sont autant de variantes plausibles.
_USAGE_LIMIT_RE = re.compile(
    r"\A.{0,40}?\b(?:hit|reached|exceeded)\b[^.\n]{0,60}?\blimits?\b"
    r".*?\bresets?\b\s*(?:at\s+)?"
    r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*"
    r"\(?\s*UTC\s*\)?[\s.!·]*\Z",
    re.I | re.S,
)


def signal_name(number: int) -> str:
    try:
        return signal.Signals(number).name
    except ValueError:
        return "inconnu"


def usage_limit_reset(text: str, now: datetime | None = None) -> datetime | None:
    """Si le texte signale une limite d'abonnement atteinte, renvoie l'instant UTC de reprise."""
    match = _USAGE_LIMIT_RE.search(text.strip())
    if not match:
        return None
    hour, minute, meridiem = int(match.group(1)), int(match.group(2) or 0), match.group(3)
    # Why: sans cette borne, « resets 99pm » deviendrait 15h par l'effet du modulo ci-dessous.
    if minute > 59 or hour > (12 if meridiem else 23):
        return None
    if meridiem:
        hour = hour % 12 + (12 if meridiem.lower() == "pm" else 0)
    now = now or datetime.now(timezone.utc)
    reset = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if reset < now:
        reset += timedelta(days=1)
    return reset


def event_label(message: AgentMessage) -> str:
    """Ce que les journaux et les alertes disent d'un événement de l'agent, sans rien citer de l'échange."""
    # Why: l'agent reçoit la mémoire de la personne à chaque message et peut la redire partout ; la conversation, elle,
    # se relit en base par son identifiant.
    if message.type == "tool_use":
        return f"tool_use: {message.content['tool']}"
    if message.type in ("assistant", "tool_result"):
        return f"{message.type}: {len(str(message.content))} caractères"
    return f"{message.type}: {str(message.content)[:200]}"


class CLIBackend(AgentBackend):
    """Agent backend that spawns the claude CLI."""

    # Nom lisible du modèle servi par ce backend, réutilisable pour l'affichage. Un backend dérivé
    # sur un autre modèle le surcharge (voir CLIOllamaBackend).
    model_label: str = "Claude"
    # Seul le compte Claude a des fenêtres d'usage ; un backend dérivé sur un autre modèle n'en relève pas.
    reports_claude_usage: bool = True

    def __init__(self):
        self._processes: dict[str, asyncio.subprocess.Process] = {}
        self._cancelled: set[str] = set()
        self._memory_kills: dict[str, int] = {}
        self._pruned_at = 0.0
        self._prune: asyncio.Task | None = None

    def _build_env(
        self, *, conversation_id: str | None = None, user_email: str | None = None, workdir: Path | None = None
    ) -> dict:
        # Why: transmission de l'environnement complet au sous-processus, pas une lecture
        # de configuration — seul ANTHROPIC_API_KEY est retiré.
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}  # noqa: TID251
        if conversation_id:
            env["AUTOMETA_CONVERSATION_ID"] = conversation_id
        if user_email:
            env["AUTOMETA_USER_EMAIL"] = user_email
        if workdir:
            env["TMPDIR"] = str(workdir)
        # Why: les notes que Claude Code prend de lui-même vont dans un dossier commun à toutes les personnes.
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
        return env

    def _extra_cmd_args(self) -> list[str]:
        """Extra CLI arguments appended before -p. Override in subclasses."""
        # Why: le hook est donné ici et non dans .claude/settings.json, qui vaut aussi pour les sessions de
        # développement du dépôt. Le moteur de secours remplace ces arguments : sa fenêtre est différente.
        instructions = shlex.quote(str(Path(__file__).with_name("relay_instructions.md")))
        settings = {
            "env": {"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": str(config.CONTEXT_RELAY_PCT)}
            if config.CONTEXT_RELAY_PCT
            else {},
            "hooks": {
                "PreCompact": [{"matcher": "auto", "hooks": [{"type": "command", "command": f"cat {instructions}"}]}]
            },
        }
        return ["--settings", json.dumps(settings)]

    def _tool_permission_args(self) -> list[str]:
        """Permission/tool flags for the CLI (allow-list + always-blocked tools)."""
        args: list[str] = []
        # Why: tout serveur (staging ou prod) tourne sous confinement conteneur — pas d'allowlist d'outils.
        if config.ENV.is_server:
            args.append("--dangerously-skip-permissions")
        elif config.ALLOWED_TOOLS:
            args.extend(["--allowedTools", config.ALLOWED_TOOLS])
        if config.DISALLOWED_TOOLS:
            # Why: AskUserQuestion ne s'affiche pas dans notre UI (réponse vide) → l'agent pose ses questions en texte.
            args.extend(["--disallowedTools", config.DISALLOWED_TOOLS])
        return args

    def _build_prompt(self, message: str, history: list[dict]) -> str:
        if not history:
            return message

        parts = []
        for msg in history:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "user":
                parts.append(f"User: {content}")
            else:
                parts.append(f"Assistant: {content}")

        parts.append(f"User: {message}")
        return "\n\n".join(parts)

    async def send_message(
        self,
        conversation_id: str,
        message: str,
        history: list[dict],
        session_id: str | None = None,
        user_email: str | None = None,
        model: str | None = None,
    ) -> AsyncIterator[AgentMessage]:
        attempts = config.CLI_TRANSIENT_MAX_RETRIES + 1
        for attempt in range(1, attempts + 1):
            outcome: dict = {
                "exit_code": None,
                "stderr": "",
                "transient_error": None,
                "usage_limit_reset": None,
                "had_real_output": False,
                "last_events": [],
                "prompt": "",
                "killed": None,
                "memory_kill": None,
            }
            # Why: fermer ce flux doit fermer la tentative, dont le `finally` arrête le processus et dépose la
            # session ; un `async for` nu la laisserait à une tâche du ramasse-miettes, après la fin du tour.
            attempt_events = self._run_attempt(
                conversation_id, message, history, session_id, user_email, outcome, model
            )
            async with contextlib.aclosing(attempt_events):
                async for agent_msg in attempt_events:
                    yield agent_msg

            if outcome["exit_code"] == 0:
                return

            # Why: une limite d'usage n'est pas transitoire (transient_error reste None), donc la
            # condition ci-dessous l'ignore et on tombe directement sur le message d'échec dédié.
            if outcome["transient_error"] and not outcome["had_real_output"] and attempt < attempts:
                logger.warning(
                    "Transient Anthropic API error (attempt %d/%d), retrying: %s",
                    attempt,
                    attempts,
                    outcome["transient_error"],
                )
                # ponytail: on ne retente que si rien d'utile n'a été streamé ; la tentative suivante
                # recalcule is_resume depuis le fichier de session (pas de collision de session-id).
                await asyncio.sleep(min(2 ** (attempt - 1), 8))
                continue

            if not outcome["usage_limit_reset"]:
                self._capture_failure(conversation_id, outcome, attempt)
            yield self._failure_message(outcome)
            return

    async def _run_attempt(
        self,
        conversation_id: str,
        message: str,
        history: list[dict],
        session_id: str | None,
        user_email: str | None,
        outcome: dict,
        model: str | None = None,
    ) -> AsyncIterator[AgentMessage]:
        is_resume = session_id is not None and session_sync.get_session_path(session_id).exists()
        # Why: _build_prompt rend le message seul quand l'historique est vide — le cas « reprise
        # sans rattrapage » est donc déjà couvert, sans branche dédiée.
        prompt = self._build_prompt(message, history)
        outcome["prompt"] = prompt

        cmd = [
            config.CLAUDE_CLI,
            "--output-format",
            "stream-json",
            "--verbose",
        ]

        if is_resume:
            cmd.extend(["--resume", session_id])
        elif session_id:
            cmd.extend(["--session-id", session_id])

        for d in config.ADDITIONAL_DIRS:
            cmd.extend(["--add-dir", d])

        system_prompt = build_system_prompt(conversation_id)
        if system_prompt:
            cmd.extend(["--system-prompt", system_prompt])

        workdir = conversation_workdir(conversation_id)
        now = time.time()
        if config.ENV.is_server and now - self._pruned_at > 3600:
            # Why: une fois l'heure par processus, en tâche de fond — effacer des clones GitHub ferait attendre ce tour ;
            # et jamais sur un poste, dont le /tmp contient d'autres dossiers nommés comme des UUID.
            self._pruned_at = now
            self._prune = asyncio.create_task(asyncio.to_thread(prune_workdirs, now))
        context = []
        if workdir:
            # Why: les outils Write et Read ne développent pas $AUTOMETA_CONVERSATION_ID — l'agent a besoin du chemin écrit.
            context.append(f"Dossier de travail de cette conversation, déjà créé : {workdir}/")
        if user_email:
            # Why: sans elle, l'agent prend l'auteur des messages pour un tiers et refuse de toucher à ses propres objets.
            context.append(f"Utilisateur courant, auteur des messages : {user_email}")
            # Why: seules les conversations ouvertes avant celle-ci — la liste ne change pas d'un tour à l'autre, et
            # le cache du prompt tient.
            try:
                titles = await asyncio.to_thread(store.list_titles_before, user_email, conversation_id, limit=15)
            except SQLAlchemyError:
                logger.warning("Titres des conversations récentes illisibles", exc_info=True)
                titles = []
            if titles:
                context.append("\nConversations récentes de l'utilisateur (date, lien, titre) :")
                context += [f"- {opened:%Y-%m-%d}  /c/{cid}  {title or 'Sans titre'}" for opened, cid, title in titles]
            try:
                memory = await asyncio.to_thread(memories.for_agent, conversation_id, user_email)
            except SQLAlchemyError as error:
                # Why: le texte de l'erreur peut citer un souvenir.
                logger.warning("Mémoire illisible : %s", type(error).__name__)
                memory = None
            if memory:
                context.append(f"\n{memory}")
        if context:
            cmd.extend(["--append-system-prompt", "\n".join(context)])
        # Why: par défaut, une reprise rejoue le prompt système du premier message ; dans une conversation à plusieurs,
        # l'agent recevrait l'adresse et la mémoire de quelqu'un d'autre que l'auteur du message.
        cmd.extend(["--system-prompt-snapshot", "off"])

        cmd.extend(self._tool_permission_args())

        cmd.extend(self._extra_cmd_args())
        if model:
            cmd.extend(["--model", model])
        # Why: `--` ends option parsing so a prompt starting with `-` isn't read as a CLI flag.
        cmd.extend(["-p", "--", prompt])

        logger.info(
            "Starting claude CLI (session=%s, resume=%s, prompt_length=%d)",
            session_id or "none",
            is_resume,
            len(prompt),
        )

        env = self._build_env(conversation_id=conversation_id, user_email=user_email, workdir=workdir)

        with tracer.start_as_current_span(
            "agent.cli.process",
            attributes={
                "conversation_id": conversation_id,
                "prompt_length": len(prompt),
                "resume": is_resume,
            },
        ) as span:
            # Why: phase spans must be parented to "process" regardless of what the runner
            # makes current (tool_span). Passing context=process_ctx explicitly to start_span
            # bypasses the current-span lookup and prevents cross-coroutine parent corruption.
            process_ctx = trace.set_span_in_context(span)
            spawn_span = tracer.start_span("agent.cli.spawn", context=process_ctx)
            first_api_span = None
            turn_span = None
            try:
                process = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=str(config.BASE_DIR),
                    env=env,
                    limit=10 * 1024 * 1024,
                    start_new_session=True,
                )
            except BaseException:
                spawn_span.end()
                raise

            logger.info("Process started with PID: %s", process.pid)

            self._processes[conversation_id] = process

            stderr_task = asyncio.create_task(self._drain_stderr(process.stderr))

            last_events: list[str] = []
            held_limit: AgentMessage | None = None

            try:
                line_count = 0
                while True:
                    line = await process.stdout.readline()
                    if not line:
                        logger.debug("EOF reached after %s lines", line_count)
                        break

                    if spawn_span is not None:
                        spawn_span.end()
                        spawn_span = None
                        first_api_span = tracer.start_span("agent.cli.first_api", context=process_ctx)

                    line_str = line.decode("utf-8").strip()
                    if not line_str:
                        continue

                    line_count += 1
                    logger.debug("Line %d: %s", line_count, line_str)

                    try:
                        event = json.loads(line_str)
                        event_type = event.get("type")

                        if event_type == "assistant":
                            if turn_span is not None:
                                turn_span.end()
                                turn_span = None
                            if first_api_span is not None:
                                first_api_span.end()
                                first_api_span = None
                        elif event_type in ("tool_result", "user") and turn_span is None:
                            turn_span = tracer.start_span("agent.cli.api_turn", context=process_ctx)
                        elif event_type == "rate_limit_event" and self.reports_claude_usage:
                            # Why: en tâche de fond — un Redis muet ferait attendre ce tour.
                            asyncio.get_running_loop().run_in_executor(None, engine_limits.record_usage, event)

                        for agent_msg in self._parse_events(event):
                            logger.debug("Parsed event: %s", agent_msg.type)
                            last_events.append(event_label(agent_msg))
                            if len(last_events) > 10:
                                last_events.pop(0)
                            # Why: une vraie limite termine le processus. Si l'agent continue après
                            # la phrase, il la citait : on la restitue comme texte normal.
                            if held_limit is not None and agent_msg.type in ("assistant", "tool_use", "tool_result"):
                                outcome["usage_limit_reset"] = None
                                yield held_limit
                                held_limit = None
                            if agent_msg.type == "assistant" and isinstance(agent_msg.content, str):
                                if reset := self._usage_limit_reset(agent_msg.content):
                                    outcome["usage_limit_reset"] = reset
                                    # Why: mis de côté plutôt que jeté — la suite du flux et le code de
                                    # sortie disent si c'était une vraie limite ou l'agent qui citait la
                                    # phrase. On le restitue dans le second cas.
                                    held_limit = agent_msg
                                    continue
                                api_error = transient_api_error(agent_msg.content)
                                if api_error:
                                    outcome["transient_error"] = api_error
                                    continue
                            if agent_msg.type in ("assistant", "tool_use", "tool_result"):
                                outcome["had_real_output"] = True
                            yield agent_msg
                    except json.JSONDecodeError:
                        logger.warning("Non-JSON line: %s", line_str)
                        yield AgentMessage(
                            type="system",
                            content=line_str,
                            raw={"raw_line": line_str},
                        )

                await process.wait()
                span.set_attribute("line_count", line_count)
                logger.info("Process exited with code: %s", process.returncode)
            finally:
                for child_span in (spawn_span, first_api_span, turn_span):
                    if child_span is not None:
                        child_span.end()
                self._processes.pop(conversation_id, None)
                outcome["memory_kill"] = self._memory_kills.pop(conversation_id, None)
                # Why: lu et effacé ici, même quand le flux est fermé avant sa fin ; resté, il ferait passer pour une
                # annulation le prochain arrêt de cette conversation par le système.
                cancelled = conversation_id in self._cancelled
                self._cancelled.discard(conversation_id)
                if process.returncode is None:
                    await self._stop(process)
                try:
                    stderr_bytes = await asyncio.wait_for(stderr_task, timeout=STOP_GRACE_SECONDS)
                except TimeoutError:
                    # Why: un petit-fils du CLI (un serveur MCP, par exemple) peut garder la sortie d'erreur ouverte
                    # après sa mort ; attendre sa fin retiendrait le tour, et le suivant, sans limite.
                    logger.warning("stderr of the CLI still open after it exited, left unread")
                    stderr_bytes = b""
                except Exception:
                    # Why: cleanup must complete so span.finish() and the error capture below still run.
                    logger.exception("stderr drain failed during cleanup")
                    stderr_bytes = b""
                if session_id:
                    try:
                        # Why: depuis la boucle, l'envoi (jusqu'à 15 Mo) bloquerait toutes les conversations du
                        # processus. Attendu : le tour suivant repart de la session sur S3.
                        await asyncio.to_thread(session_sync.upload_session, session_id)
                    except Exception:
                        # Why: cleanup must complete so span.finish() and the error capture below still run.
                        logger.exception("session upload failed during cleanup")
                logger.info("Cleaned up conversation %s", conversation_id)

            stderr_str = stderr_bytes.decode("utf-8", errors="replace")
            span.set_attribute("exit_code", process.returncode)
            outcome["exit_code"] = process.returncode
            outcome["stderr"] = stderr_str
            outcome["last_events"] = list(last_events)

            # Why: le CLI rattrape SIGTERM et sort lui-même en 143, et un shell rend 137 pour un SIGKILL.
            received = {137: 9, 143: 15}.get(process.returncode, max(-process.returncode, 0))

            # Why: code 0, l'agent a fini normalement ; un signal, on l'a arrêté.
            # Dans les deux cas la phrase n'était pas la limite du CLI, qui sort de lui-même en erreur.
            if held_limit is not None and (process.returncode == 0 or received):
                outcome["usage_limit_reset"] = None
                yield held_limit

            # Why: a signal is ours on cancel or memory guard, otherwise the system (memory, restart) sent it.
            if received and not cancelled and outcome["memory_kill"] is None:
                outcome["killed"] = {"signal": received, "memory": memory_introspect.container_memory()}
                logger.error(
                    "CLI tué par le système : conversation=%s signal=%s memoire_conteneur=%s",
                    conversation_id,
                    received,
                    outcome["killed"]["memory"],
                )

            if process.returncode != 0:
                stderr_tail = stderr_str[-2000:] if len(stderr_str) > 2000 else stderr_str
                span.set_status(Status(StatusCode.ERROR))
                span.set_attribute("stderr", stderr_tail)
                span.set_attribute("last_events", last_events)
                logger.error(
                    "CLI process error: conversation=%s exit_code=%s api_error=%s stderr=%s last_events=%s",
                    conversation_id,
                    process.returncode,
                    outcome["transient_error"],
                    stderr_tail,
                    last_events,
                )

    def _usage_limit_reset(self, text: str) -> datetime | None:
        return usage_limit_reset(text)

    def _failure_message(self, outcome: dict) -> AgentMessage:
        reset = outcome["usage_limit_reset"]
        if reset:
            return AgentMessage(
                type="limit",
                content=(
                    f"Vous avez atteint la limite d'utilisation du modèle {self.model_label}. "
                    f"L'accès sera rétabli {format_future_date(reset)} (heure de Paris). "
                    "Merci de patienter jusque-là avant de relancer votre demande."
                ),
                raw={"reset": reset.isoformat(), "code": outcome["exit_code"]},
            )
        if outcome["transient_error"]:
            return AgentMessage(
                type="error",
                content=API_DOWN_MESSAGE,
                raw={"code": outcome["exit_code"], "transient": True, "api_error": outcome["transient_error"]},
            )
        stderr = outcome["stderr"]
        if (memory := outcome["memory_kill"]) is not None:
            return AgentMessage(
                type="error",
                content=(
                    f"L'agent a été arrêté : il occupait {memory // (1024 * 1024)} Mio de mémoire et menaçait de "
                    "bloquer le serveur pour tout le monde. Relancez votre demande en la découpant, par exemple un "
                    "fichier ou quelques pages à la fois."
                ),
                raw={"stderr": stderr, "code": outcome["exit_code"], "memory_kill": memory},
            )
        if killed := outcome["killed"]:
            # Why: le noyau à court de mémoire envoie SIGKILL ; SIGTERM est la demande d'arrêt d'un serveur qui s'éteint.
            cause = (
                "probablement parce que le serveur redémarrait"
                if killed["signal"] == signal.SIGTERM
                else "probablement faute de mémoire dans le conteneur"
            )
            return AgentMessage(
                type="error",
                content=(
                    f"L'agent a été tué par le système (signal {killed['signal']}, {signal_name(killed['signal'])}), "
                    f"{cause}. Relancez votre demande ; "
                    "si cela se reproduit, signalez-le à l'équipe."
                ),
                raw={"stderr": stderr, "code": outcome["exit_code"], **killed},
            )
        return AgentMessage(
            type="error",
            content=f"Process exited with code {outcome['exit_code']}: {stderr}",
            raw={"stderr": stderr, "code": outcome["exit_code"]},
        )

    def _capture_failure(self, conversation_id: str, outcome: dict, attempt: int) -> None:
        with sentry_sdk.push_scope() as scope:
            scope.set_extra("conversation_id", conversation_id)
            scope.set_extra("exit_code", outcome["exit_code"])
            scope.set_extra("stderr", outcome["stderr"][-2000:])
            scope.set_extra("attempts", attempt)
            scope.set_extra("api_error", outcome["transient_error"])
            scope.set_extra("prompt_length", len(outcome["prompt"]))
            scope.set_extra("last_events", outcome["last_events"])
            sentry_sdk.capture_message(
                f"CLI process error (exit {outcome['exit_code']})",
                level="error",
                scope=scope,
            )

    @staticmethod
    async def _drain_stderr(stream: asyncio.StreamReader, max_bytes: int = 10 * 1024) -> bytes:
        buf = bytearray()
        while True:
            line = await stream.readline()
            if not line:
                break
            buf.extend(line)
            if len(buf) > max_bytes:
                buf = buf[-max_bytes:]
        return bytes(buf)

    def _parse_events(self, event: dict) -> list[AgentMessage]:
        event_type = event.get("type")

        if event_type == "assistant":
            msg_payload = event.get("message", {})
            content_blocks = msg_payload.get("content", [])

            messages: list[AgentMessage] = []
            for block in content_blocks:
                block_type = block.get("type")

                if block_type == "text":
                    text = block.get("text", "").strip()
                    if text:
                        messages.append(
                            AgentMessage(
                                type="assistant",
                                content=text,
                                raw=event,
                            )
                        )

                elif block_type == "tool_use":
                    messages.append(
                        AgentMessage(
                            type="tool_use",
                            content={
                                "tool": block.get("name"),
                                "id": block.get("id"),
                                "input": block.get("input"),
                            },
                            raw=event,
                        )
                    )

            return messages

        if event_type == "tool_use":
            return [
                AgentMessage(
                    type="tool_use",
                    content={
                        "tool": event.get("tool") or event.get("name"),
                        "input": event.get("input"),
                    },
                    raw=event,
                )
            ]

        if event_type == "tool_result":
            return [
                AgentMessage(
                    type="tool_result",
                    content={
                        "tool": event.get("tool"),
                        "output": event.get("output"),
                    },
                    raw=event,
                )
            ]

        if event_type == "user":
            msg_payload = event.get("message", {})
            content_blocks = msg_payload.get("content", [])
            # Why: le CLI rend en texte, et non en blocs, le résumé d'une conversation demandé par /compact.
            if isinstance(content_blocks, str):
                return []

            for block in content_blocks:
                if block.get("type") == "tool_result":
                    result_content = block.get("content", "")
                    return [
                        AgentMessage(
                            type="tool_result",
                            # Why: l'appel et l'issue se lisent avant la sortie, que l'historique ne lit qu'en partie.
                            content={
                                "tool": block.get("tool_use_id", "")[:8],
                                "tool_use_id": block.get("tool_use_id"),
                                "is_error": block.get("is_error"),
                                "output": result_content,
                            },
                            raw=event,
                        )
                    ]
            return []

        if event_type == "system":
            return [
                AgentMessage(
                    type="system",
                    content=event.get("message") or event.get("subtype"),
                    raw=event,
                )
            ]

        if event_type == "error":
            return [
                AgentMessage(
                    type="error",
                    content=event.get("message") or str(event),
                    raw=event,
                )
            ]

        if event_type == "result":
            raw = dict(event)
            if "usage" in event:
                raw["usage"] = event["usage"]
            return [
                AgentMessage(
                    type="system",
                    content=f"Completed: {event.get('subtype', 'done')}",
                    raw=raw,
                )
            ]

        return []

    async def cancel(self, conversation_id: str) -> bool:
        process = self._processes.get(conversation_id)
        if not process:
            return False

        self._cancelled.add(conversation_id)
        await self._stop(process)

        # Why: pendant l'attente, le tour suivant de la conversation a pu lancer son propre processus.
        if self._processes.get(conversation_id) is process:
            del self._processes[conversation_id]
        return True

    @staticmethod
    async def _stop(process: asyncio.subprocess.Process) -> None:
        """Arrête le CLI et ses descendants : SIGTERM, puis SIGKILL passé le délai de grâce."""
        process_tree.kill_tree(process.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(process.wait(), timeout=STOP_GRACE_SECONDS)
        except TimeoutError:
            process_tree.kill_tree(process.pid, signal.SIGKILL)

    def agent_pids(self) -> dict[str, int]:
        """Le pid de chaque CLI en cours, hors ceux déjà tués pour la mémoire."""
        return {
            conv_id: process.pid
            for conv_id, process in self._processes.items()
            if process.returncode is None and conv_id not in self._memory_kills
        }

    def kill_for_memory(self, conversation_id: str, memory: int) -> None:
        """Tue sur-le-champ le CLI d'une conversation et ses descendants, qui occupaient `memory` octets."""
        self._memory_kills[conversation_id] = memory
        process_tree.kill_tree(self._processes[conversation_id].pid, signal.SIGKILL)

    @property
    def _running(self) -> set[str]:
        return {conv_id for conv_id, process in self._processes.items() if process.returncode is None}

    def is_running(self, conversation_id: str) -> bool:
        process = self._processes.get(conversation_id)
        return process is not None and process.returncode is None
