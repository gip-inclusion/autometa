"""Les tours : un seul ouvert par conversation, pris par un seul processus, clos une seule fois."""

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import aliased

from web import access
from web.db import get_db
from web.helpers import utcnow
from web.models import Conversation as ConvModel
from web.models import Turn as TurnModel

# Comment un tour finit. Une fin propre (CLEAN) fait partir les messages en attente.
CLEAN = "clean"
# Why: le moteur a fini sans erreur mais n'a rien écrit ; la file continue comme après une fin propre.
EMPTY = "empty"
STOPPED = "stopped"
FAILED = "failed"
LIMIT = "limit"
BUDGET = "budget"
# Why: le garde-fou mémoire a arrêté le moteur ; reposer la même question le remplirait de nouveau.
MEMORY = "memory"
SHUTDOWN = "shutdown"
LOST = "lost"
# Why: l'auteur du tour a perdu le droit d'écrire avant qu'il ne se joue ; la file continue comme après une fin propre.
REFUSED = "refused"
# Les fins sans réponse que personne n'a demandées et qu'un nouvel essai peut corriger tout de suite.
TO_RETRY = (EMPTY, FAILED, SHUTDOWN, LOST)
UNEXPECTED_ERROR = "*Une erreur s'est produite, merci de réessayer.*"


@dataclass
class Turn:
    """Un tour à jouer : sa conversation, sa question, la demande pour l'agent, et au nom de qui."""

    id: int
    conversation_id: str
    question_id: int
    prompt: str
    user: str | None
    from_slack: bool = False
    trace_headers: dict | None = None
    refused: bool = False


@dataclass
class Closed:
    """Ce qu'a donné la clôture d'un tour : le tour clos (None pour une conversation sans tour), et celui qui suit."""

    turn_id: int | None
    next: Turn | None = None


def open_turn(session, conv_id: str) -> TurnModel | None:
    """Le tour de la conversation qui n'est pas fini, s'il y en a un, verrouillé jusqu'à la fin de la transaction."""
    # Why: `take_turn` ne verrouille que la ligne du tour ; sans ce verrou, une clôture lirait un tour encore
    # `pending` qu'un processus est en train de prendre, et le croirait sans moteur à attendre.
    return session.scalars(
        select(TurnModel).where(TurnModel.conversation_id == conv_id, TurnModel.status != "done").with_for_update()
    ).first()


class TurnsMixin:
    def submit_turn(self, conv_id: str, question_id: int, prompt: str, trace_headers: dict | None = None) -> bool:
        """Donne sa demande au tour ouvert pour cette question, qui devient prêt à jouer ; faux s'il n'attend plus."""
        with get_db() as session:
            turn = session.scalars(
                select(TurnModel)
                .where(
                    TurnModel.conversation_id == conv_id,
                    TurnModel.question_id == question_id,
                    TurnModel.status == "opening",
                )
                .with_for_update()
            ).first()
            if turn is None:
                return False
            turn.prompt, turn.trace_headers, turn.status = prompt, trace_headers, "pending"
            return True

    def take_turn(self, worker: str, busy: list[str] | None = None) -> Turn | None:
        """Prend pour `worker` le plus ancien tour prêt à jouer, hors des conversations `busy` ; None s'il n'y en a pas."""
        with get_db() as session:
            # Why: un tour arrêté dont le processus n'a pas encore lâché le moteur (clos, sans date de fin, et qui
            # battait il y a moins de 30 s) retient le suivant : jamais deux moteurs sur une conversation, quel
            # que soit le processus qui prend la suite.
            stopping = aliased(TurnModel)
            held = (
                select(stopping.id)
                .where(
                    stopping.conversation_id == TurnModel.conversation_id,
                    stopping.status == "done",
                    stopping.ended_at.is_(None),
                    stopping.heartbeat_at > utcnow() - timedelta(seconds=30),
                )
                .exists()
            )
            # Why: SKIP LOCKED — deux processus qui demandent en même temps prennent chacun un tour différent,
            # sans s'attendre ; un tour n'est donc joué qu'une fois.
            turn = session.scalars(
                select(TurnModel)
                .where(TurnModel.status == "pending", TurnModel.conversation_id.not_in(busy or []), ~held)
                .order_by(TurnModel.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            ).first()
            if turn is None:
                return None
            turn.status, turn.worker = "running", worker
            turn.started_at = turn.heartbeat_at = utcnow()
            # Why: le tour a pu attendre un créneau longtemps, et son auteur perdre entre-temps le droit d'écrire :
            # il est pris, pour être clos par qui le prend, mais ne se joue pas.
            conv = session.get(ConvModel, turn.conversation_id)
            return Turn(
                turn.id,
                turn.conversation_id,
                turn.question_id,
                turn.prompt,
                turn.user_email,
                trace_headers=turn.trace_headers,
                refused=not access.can_write(conv, turn.user_email),
            )

    def hand_back(self, turn_id: int) -> None:
        """Rend prêt à jouer un tour qu'un processus a pris en s'arrêtant, sans l'avoir commencé."""
        with get_db() as session:
            session.execute(
                update(TurnModel)
                .where(TurnModel.id == turn_id, TurnModel.status == "running")
                .values(status="pending", worker=None, started_at=None, heartbeat_at=None)
            )

    def release_turn(self, turn_id: int) -> None:
        """Dit que le processus qui jouait ce tour, clos par un autre, a lâché son moteur : le suivant peut partir."""
        with get_db() as session:
            session.execute(
                update(TurnModel)
                .where(TurnModel.id == turn_id, TurnModel.status == "done", TurnModel.ended_at.is_(None))
                .values(ended_at=utcnow())
            )

    def beat(self, turn_ids: list[int]) -> set[int]:
        """Dit de ces tours qu'ils tournent encore ; rend ceux qui sont toujours ouverts, les autres ont été clos."""
        if not turn_ids:
            return set()
        with get_db() as session:
            # Why: un tour arrêté dont le moteur vit encore bat aussi — il retient le tour suivant de sa
            # conversation tant que ce processus le joue, pas pendant un délai fixe.
            held = and_(TurnModel.status == "done", TurnModel.ended_at.is_(None))
            beaten = session.execute(
                update(TurnModel)
                .where(TurnModel.id.in_(turn_ids), or_(TurnModel.status == "running", held))
                .values(heartbeat_at=utcnow())
                .returning(TurnModel.id, TurnModel.status)
            )
            return {turn_id for turn_id, status in beaten if status == "running"}

    def outcome_of(self, conv_id: str, question_id: int) -> str | None:
        """Comment a fini le dernier tour joué pour cette question ; None s'il n'est pas clos."""
        with get_db() as session:
            played = select(TurnModel.outcome).where(
                TurnModel.conversation_id == conv_id, TurnModel.question_id == question_id
            )
            return session.scalar(played.order_by(TurnModel.id.desc()).limit(1))

    def ended_to_retry(self, conv_id: str) -> bool:
        """Vrai si le dernier tour de la conversation a fini sans réponse, sans qu'on l'ait arrêté : à redemander."""
        with get_db() as session:
            last = select(TurnModel.outcome).where(TurnModel.conversation_id == conv_id).order_by(TurnModel.id.desc())
            return session.scalar(last.limit(1)) in TO_RETRY

    def lost_turns(
        self, mine: list[int], silent: int, unsubmitted: int, legacy: int
    ) -> list[tuple[str, int | None, str | None]]:
        """Les tours que plus personne ne joue (conversation, tour, état) : muets, jamais soumis, ou d'avant la table."""
        now = utcnow()
        with get_db() as session:
            silent_run = and_(TurnModel.status == "running", TurnModel.heartbeat_at < now - timedelta(seconds=silent))
            never_sent = and_(
                TurnModel.status == "opening", TurnModel.created_at < now - timedelta(seconds=unsubmitted)
            )
            lost = session.execute(
                select(TurnModel.conversation_id, TurnModel.id, TurnModel.status).where(
                    or_(silent_run, never_sent), TurnModel.id.not_in(mine)
                )
            ).all()
            # Why: un tour lancé avant cette table n'y a pas de ligne ; personne ne le libérerait autrement.
            untracked = session.scalars(
                select(ConvModel.id).where(
                    ConvModel.needs_response == 1,
                    ConvModel.updated_at < now - timedelta(seconds=legacy),
                    ~select(TurnModel.id)
                    .where(TurnModel.conversation_id == ConvModel.id, TurnModel.status != "done")
                    .exists(),
                )
            ).all()
            return [*(tuple(row) for row in lost), *((conv_id, None, None) for conv_id in untracked)]
