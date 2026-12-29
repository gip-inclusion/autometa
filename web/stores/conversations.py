"""Conversation, message, flag, and usage persistence."""

import json
import logging
import uuid
from collections import Counter
from datetime import datetime
from itertools import takewhile
from typing import Optional

from sqlalchemy import ColumnElement, case, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from web import access, config, dashboard_context, session_sync, slack_context
from web.db import get_db
from web.helpers import new_conv_id, utcnow
from web.models import Conversation as ConvModel
from web.models import ConversationMember as MemberModel
from web.models import Message as MsgModel
from web.models import PinnedItem as PinModel
from web.models import Report as ReportModel
from web.models import Turn as TurnModel
from web.models import UploadedFile as FileModel
from web.models import UsageEvent as UsageEventModel
from web.models import User as UserModel
from web.redaction import redact
from web.stores.records import (
    Conversation,
    Message,
    conv_with_report_row,
    model_to_message,
    model_to_report,
    page_entries,
    with_status,
)
from web.stores.turns import CLEAN, EMPTY, LOST, REFUSED, Closed, Turn, open_turn

logger = logging.getLogger(__name__)

# Why: ces lignes du fil disent qui devient membre ou cesse de l'être ; ni questions ni réponses, elles ne comptent
# pour rien de ce qui se lit comme un tour, et l'agent ne les reçoit pas.
MEMBER_LINES = ("member_joined", "member_left")
# Why: ce que le fil montre d'un échange ; les appels d'outils sont dans le panneau latéral.
THREAD_KINDS = (
    "user",
    "assistant",
    "report",
    "limit",
    "model_notice",
    "slack_context",
    "dashboard_context",
    "dashboard_target",
    "memory_proposal",
)
# Ce que porte, à la place d'une adresse, la ligne unique des membres venus ensemble d'un canal privé Slack.
FROM_CHANNEL = "slack-channel"


def insert_conversation(session, model: ConvModel) -> str:
    """Ajoute la conversation sous un identifiant tiré au sort, tiré à nouveau, quelques fois au plus, s'il est pris."""
    # Why: sur 32⁸ identifiants, cinq tirages pris de suite ne sont pas le hasard mais un tirage bloqué.
    for _ in range(5):
        model.id = new_conv_id()
        try:
            with session.begin_nested():
                session.add(model)
            return model.id
        except IntegrityError:
            # Why: seule une clé déjà prise appelle un autre tirage ; toute autre erreur d'intégrité reviendrait à chacun.
            if session.get(ConvModel, model.id) is None:
                raise
            logger.info("Identifiant de conversation déjà pris, nouveau tirage")
    raise RuntimeError("Identifiant de conversation déjà pris à chaque tirage")


def insert_message(
    session, conv: ConvModel, type: str, content: str, author: str | None = None, queued_at: datetime | None = None
) -> Message:
    """Ajoute un message, secrets masqués ; une question est de `author`, ou de la propriétaire, et la première titre."""
    # Why: les sorties d'outil arrivent telles quelles — DSN, jeton Matomo, JWT ont été retrouvés en clair en base.
    content = redact(content)
    written_by = (author or conv.user_id or "").lower() or None if type == "user" else None
    # Why: qui devient membre en écrivant voit sa ligne juste avant son message.
    if written_by:
        join(session, conv, written_by)
    msg = Message(conversation_id=conv.id, type=type, content=content, author_email=written_by)
    model = MsgModel(
        conversation_id=conv.id,
        type=type,
        role=type,
        content=content,
        author_email=written_by,
        timestamp=msg.created_at,
        queued_at=queued_at,
    )
    session.add(model)
    session.flush()
    msg.id = model.id
    if conv.title is None and type == "user":
        conv.title = content[:80] + ("..." if len(content) > 80 else "")
    conv.updated_at = utcnow()
    return msg


def join(session, conv: ConvModel, email: str, added_by: str | None = None) -> bool:
    """Fait de cette personne un membre, ajoutée par `added_by` ou entrée d'elle-même ; faux si elle l'était déjà."""
    email = email.lower()
    if access.is_member(conv, email):
        return False
    conv.memberships.append(MemberModel(email=email, added_by=(added_by or email).lower(), added_at=utcnow()))
    member_line(session, conv, "member_joined", email)
    return True


def unjoin(session, conv: ConvModel, email: str) -> None:
    """Retire, avec sa ligne, qui n'est entré qu'en mettant des messages en attente, une fois tous retirés sans partir."""
    email = email.lower()
    entered = [m for m in conv.memberships if m.email == email and m.added_by == email]
    if not entered or any(author_of(conv, e) == email for e in conv.pending_messages or []):
        return
    theirs = select(MsgModel.id).where(MsgModel.conversation_id == conv.id, MsgModel.author_email == email)
    if session.scalar(theirs.where(MsgModel.type == "user").limit(1)):
        return
    conv.memberships = [m for m in conv.memberships if m not in entered]
    line = session.scalar(theirs.where(MsgModel.type == "member_joined").order_by(MsgModel.id.desc()).limit(1))
    session.execute(delete(MsgModel).where(MsgModel.id == line))


def member_line(session, conv: ConvModel, type: str, email: str) -> None:
    """Écrit dans le fil que cette personne devient membre ou cesse de l'être : son adresse, sous l'un des `MEMBER_LINES`."""
    line = MsgModel(
        conversation_id=conv.id, type=type, role=type, content=email, author_email=email, timestamp=utcnow()
    )
    session.add(line)
    session.flush()


def claim_turn(session, c: ConvModel, author: str | None = None) -> TurnModel | None:
    """Ouvre un tour dans la conversation, au nom de `author` ou de sa propriétaire, si aucun n'y tourne ; None sinon."""
    # Why: le temps d'un déploiement, l'ancien code peut libérer une conversation sans clore la ligne de son tour ;
    # tant qu'elle est ouverte, la conversation est prise.
    open_row = select(TurnModel.id).where(TurnModel.conversation_id == c.id, TurnModel.status != "done").exists()
    claimed = session.execute(
        update(ConvModel)
        .where(ConvModel.id == c.id, ConvModel.needs_response == 0, ~open_row)
        .values(needs_response=1, turn_user=author, updated_at=utcnow())
        .returning(ConvModel.id)
    )
    if claimed.first() is None:
        return None
    return begin_turn(session, c, author)


def begin_turn(session, c: ConvModel, author: str | None, trace_headers: dict | None = None) -> TurnModel:
    """La ligne d'un tour qui s'ouvre : son identité est fixée ici, une fois, pour le runner comme pour l'audit."""
    turn = TurnModel(
        conversation_id=c.id,
        user_email=(author or c.user_id or "").lower() or None,
        trace_headers=trace_headers,
        status="opening",
        created_at=utcnow(),
    )
    session.add(turn)
    return turn


def author_of(c: ConvModel, entry: dict | None = None) -> str:
    """Au nom de qui part un message en attente, ou sans lui le tour en cours : par défaut, la propriétaire."""
    return ((entry.get("author") if entry else c.turn_user) or c.user_id or "").lower()


def sendable(c: ConvModel) -> list[dict]:
    """Les messages en attente de qui peut encore écrire ; ceux des autres attendent d'être écartés ou rendus."""
    return [e for e in with_status(c.pending_messages or [], "waiting") if access.can_write(c, author_of(c, e))]


def head_run(c: ConvModel) -> list[dict]:
    """Les messages d'une même personne en tête de la file : un tour se joue au nom d'une seule, dans l'ordre d'envoi."""
    waiting = sendable(c)
    return list(takewhile(lambda entry: author_of(c, entry) == author_of(c, waiting[0]), waiting))


def take_back(c: ConvModel, author: str | None, from_slack: bool) -> None:
    """Dès que sa propriétaire y écrit depuis le site, une conversation venue de Slack n'est plus ouverte à son fil."""
    if c.origin == "slack" and not from_slack and not c.slack_locked and access.is_owner(c, author or c.user_id):
        c.slack_locked = True
        c.access = access.SHARED if c.access == access.OPEN else c.access


def leave(session, c: ConvModel, group: list[dict]) -> tuple[list[Message], str, bool]:
    """Fait partir ces messages en attente : les questions, le fil Slack des mentions ; et la demande pour l'agent."""
    c.pending_messages = [entry for entry in c.pending_messages if entry not in group] or None
    sent = []
    for entry in group:
        written_at = datetime.fromisoformat(entry["created_at"])
        sent.append(insert_message(session, c, "user", entry["content"], entry.get("author"), written_at))
        if entry.get("dashboard"):
            insert_message(session, c, "dashboard_context", entry["dashboard"])
    # Why: les questions d'avant la dernière reviennent par le rattrapage, sans ce que la page montrait.
    beside = next((entry for entry in reversed(group) if entry.get("dashboard")), {})
    earlier = None if beside is group[-1] else beside.get("content")
    asked = dashboard_context.prompt(beside.get("dashboard"), sent[-1].content, earlier)
    # Why: une mention Slack attend avec le fil venu depuis la demande précédente ; il part en message à part sous
    # les questions, et la dernière demande revient telle que l'agent doit la lire, fil compris.
    threads = [entry["slack"] for entry in group if entry.get("slack")]
    if not threads:
        return sent, asked, False
    thread = slack_context.merged(threads)
    insert_message(session, c, "slack_context", thread)
    return sent, slack_context.prompt(thread, asked), True


def depart(session, c: ConvModel, turn: TurnModel, group: list[dict]) -> Turn:
    """Fait partir ces messages en attente dans ce tour, qui devient prêt à jouer."""
    sent, asked, from_slack = leave(session, c, group)
    turn.question_id, turn.prompt, turn.status = sent[-1].id, asked, "pending"
    session.flush()
    return Turn(turn.id, c.id, sent[-1].id, asked, turn.user_email, from_slack, turn.trace_headers)


def lock_conversation(session, conv_id: str) -> Optional[ConvModel]:
    """La conversation verrouillée jusqu'à la fin de la transaction ; on peut toujours lui ajouter des messages."""
    return session.scalars(select(ConvModel).where(ConvModel.id == conv_id).with_for_update(key_share=True)).first()


class ConversationsMixin:
    def create_conversation(
        self,
        user_id: Optional[str] = None,
        conv_type: str = "exploration",
        file_path: Optional[str] = None,
        slack_thread: tuple[str, str] | None = None,
        private: bool = False,
    ) -> Conversation:
        """Une conversation neuve ; avec `slack_thread` (canal, fil), elle vient de Slack et garde son fil."""
        conv = Conversation(
            user_id=user_id,
            conv_type=conv_type,
            file_path=file_path,
            origin="slack" if slack_thread else "web",
            slack_channel=slack_thread[0] if slack_thread else None,
            slack_thread_ts=slack_thread[1] if slack_thread else None,
            # Why: une conversation venue de Slack prend les demandes de toute personne admise dans son fil, sauf née
            # hors d'un canal public : elle est alors privée.
            access=access.RESTRICTED if private else access.OPEN if slack_thread else access.SHARED,
        )

        with get_db() as session:
            model = ConvModel(
                user_id=conv.user_id,
                title=conv.title,
                session_id=conv.session_id,
                conv_type=conv.conv_type,
                file_path=conv.file_path,
                status=conv.status,
                origin=conv.origin,
                slack_channel=conv.slack_channel,
                slack_thread_ts=conv.slack_thread_ts,
                access=conv.access,
                created_at=conv.created_at,
                updated_at=conv.updated_at,
            )
            conv.id = insert_conversation(session, model)

        return conv

    def get_conversation(
        self, conv_id: str, include_messages: bool = True, user_id: Optional[str] = None
    ) -> Optional[Conversation]:
        with get_db() as session:
            stmt = (
                select(ConvModel, PinModel.pinned_at, PinModel.label)
                .outerjoin(PinModel, (PinModel.item_id == ConvModel.id) & (PinModel.item_type == "conversation"))
                .where(ConvModel.id == conv_id)
            )
            if user_id:
                stmt = stmt.where(ConvModel.user_id == user_id)

            row = session.execute(stmt).first()
            if not row:
                return None

            c, p_pinned_at, p_label = row

            messages = []
            if include_messages:
                msg_models = session.scalars(
                    select(MsgModel).where(MsgModel.conversation_id == conv_id).order_by(MsgModel.timestamp)
                ).all()
                messages = [model_to_message(m) for m in msg_models]

            report_model = session.scalars(select(ReportModel).where(ReportModel.conversation_id == conv_id)).first()

            report = None
            if report_model:
                report = model_to_report(report_model)

            usage_extra = None
            if c.usage_extra:
                usage_extra = json.loads(c.usage_extra)

            return Conversation(
                id=c.id,
                user_id=c.user_id,
                title=c.title,
                session_id=c.session_id,
                engine_state=c.engine_state,
                pending_messages=c.pending_messages or [],
                conv_type=c.conv_type or "exploration",
                file_path=c.file_path,
                status=c.status or "active",
                pr_url=c.pr_url,
                forked_from=c.forked_from,
                messages=messages,
                report=report,
                usage_input_tokens=c.usage_input_tokens or 0,
                usage_output_tokens=c.usage_output_tokens or 0,
                usage_cache_creation_tokens=c.usage_cache_creation_tokens or 0,
                usage_cache_read_tokens=c.usage_cache_read_tokens or 0,
                usage_backend=c.usage_backend,
                usage_extra=usage_extra,
                pinned_at=p_pinned_at,
                pinned_label=p_label,
                flagged_at=c.flagged_at,
                flag_reason=c.flag_reason,
                flag_user_id=c.flag_user_id,
                needs_response=bool(c.needs_response) if c.needs_response else False,
                origin=c.origin,
                slack_channel=c.slack_channel,
                slack_thread_ts=c.slack_thread_ts,
                slack_message_ts=c.slack_message_ts,
                slack_question_id=c.slack_question_id,
                slack_locked=bool(c.slack_locked),
                access=c.access,
                members=c.members,
                turn_user=c.turn_user,
                created_at=c.created_at,
                updated_at=c.updated_at,
            )

    def get_conversations_by_ids(self, conv_ids: list[str], readable: ColumnElement[bool]) -> dict[str, Conversation]:
        """Celles de ces conversations que `readable` laisse passer, par identifiant."""
        if not conv_ids:
            return {}
        with get_db() as session:
            models = session.scalars(select(ConvModel).where(ConvModel.id.in_(conv_ids), readable)).all()
            return {
                c.id: Conversation(
                    id=c.id,
                    user_id=c.user_id,
                    title=c.title,
                    session_id=c.session_id,
                    engine_state=c.engine_state,
                    conv_type=c.conv_type or "exploration",
                    file_path=c.file_path,
                    status=c.status or "active",
                    pr_url=c.pr_url,
                    forked_from=c.forked_from,
                    access=c.access,
                    created_at=c.created_at,
                    updated_at=c.updated_at,
                )
                for c in models
            }

    def fork_conversation(self, source_conv_id: str, new_user_id: str) -> Optional[Conversation]:
        """Deep copy a conversation for a new user."""
        source = self.get_conversation(source_conv_id, include_messages=True)
        if not source:
            return None

        now = utcnow()

        # Why: session_id porte la session du moteur primaire, qui est aussi dans engine_state —
        # une copie par session source, partagée par les deux pointeurs, sinon ils divergeraient.
        engine_sessions = [(e or {}).get("session_id") for e in (source.engine_state or {}).values()]
        copies: dict[str, str] = {}
        for src_session in [*engine_sessions, source.session_id]:
            if src_session and src_session not in copies:
                candidate = str(uuid.uuid4())
                if session_sync.copy_session(src_session, candidate):
                    copies[src_session] = candidate

        # Why: la copie reprend l'avis qui dit son modèle ; elle garde donc ce modèle même sans la session.
        new_engine_state = {
            backend: {**entry, "session_id": copies.get(entry.get("session_id")), "seen_through": None}
            for backend, entry in (source.engine_state or {}).items()
            if entry and (entry.get("session_id") in copies or entry.get("model"))
        }
        new_session_id = copies.get(source.session_id)

        with get_db() as session:
            model = ConvModel(
                user_id=new_user_id,
                title=source.title,
                session_id=new_session_id,
                conv_type=source.conv_type,
                file_path=source.file_path,
                status="active",
                forked_from=source_conv_id,
                # Why: la table d'accès refuse de dupliquer une conversation privée ; si elle le permet un jour, ou si
                # l'on passe à côté d'elle, la copie ne devient pas lisible de tous pour autant.
                access=access.RESTRICTED if source.access == access.RESTRICTED else access.SHARED,
                created_at=now,
                updated_at=now,
            )
            new_id = insert_conversation(session, model)

            # Why: la copie n'a aucun membre ; elle ne dit donc de personne qu'il l'est devenu ou a cessé de l'être.
            copied = [m for m in source.messages if m.type not in MEMBER_LINES]
            old_ids = [m.id for m in copied]
            new_msgs = []
            for msg in copied:
                new_msg = MsgModel(
                    conversation_id=new_id,
                    type=msg.type,
                    role=msg.type,
                    content=msg.content,
                    author_email=msg.author_email,
                    timestamp=msg.created_at,
                )
                session.add(new_msg)
                new_msgs.append(new_msg)
            # Why: la copie cite les chemins des pièces jointes ; sans leurs lignes, rien ne les remet sur le disque.
            columns = [c.key for c in FileModel.__table__.columns if c.key not in ("id", "conversation_id")]
            for f in session.scalars(select(FileModel).where(FileModel.conversation_id == source_conv_id)).all():
                session.add(FileModel(conversation_id=new_id, **{c: getattr(f, c) for c in columns}))
            session.flush()

            for backend, entry in new_engine_state.items():
                old_seen = ((source.engine_state or {}).get(backend) or {}).get("seen_through")
                # Why: le dernier message vu peut être une ligne que la copie ne reprend pas ; elle repart de celui d'avant.
                seen = [new.id for old, new in zip(old_ids, new_msgs) if old <= (old_seen or 0)]
                if seen and entry["session_id"]:
                    entry["seen_through"] = seen[-1]
            model.engine_state = new_engine_state or None

        return self.get_conversation(new_id, include_messages=True)

    def list_conversations(
        self,
        user_id: Optional[str] = None,
        limit: int = 50,
        conv_type: Optional[str] = None,
        exclude_report_containers: bool = True,
        member: Optional[str] = None,
    ) -> list[Conversation]:
        """Les conversations de `user_id`, ou celles dont `member` est membre sans en être la propriétaire."""
        with get_db() as session:
            stmt = select(ConvModel, ReportModel.id, ReportModel.title).outerjoin(
                ReportModel, ReportModel.conversation_id == ConvModel.id
            )

            if user_id:
                stmt = stmt.where(ConvModel.user_id == user_id)
            if member:
                stmt = stmt.where(access.member_is(member))

            if conv_type:
                stmt = stmt.where(ConvModel.conv_type == conv_type)
            else:
                stmt = stmt.where(or_(ConvModel.conv_type == "exploration", ConvModel.conv_type.is_(None)))

            if exclude_report_containers:
                stmt = stmt.where(ReportModel.id.is_(None))

            stmt = stmt.order_by(ConvModel.updated_at.desc()).limit(limit)
            rows = session.execute(stmt).all()
            return [conv_with_report_row(conv, report_id, report_title) for conv, report_id, report_title in rows]

    def list_conversation_authors(self, readable: ColumnElement[bool]) -> list[dict]:
        """Personnes ayant des conversations que `readable` laisse passer, avec leur nombre — les plus prolifiques d'abord."""
        with get_db() as session:
            stmt = (
                select(ConvModel.user_id, func.count(ConvModel.id))
                .where(or_(ConvModel.conv_type == "exploration", ConvModel.conv_type.is_(None)))
                .where(ConvModel.user_id.is_not(None), readable)
                .group_by(ConvModel.user_id)
                .order_by(func.count(ConvModel.id).desc(), ConvModel.user_id)
            )
            return [{"user_id": uid, "count": count} for uid, count in session.execute(stmt).all()]

    def flag_conversation(self, conv_id: str, user_id: str, reason: str) -> bool:
        with get_db() as session:
            c = session.get(ConvModel, conv_id)
            if not c:
                return False
            c.flagged_at = utcnow()
            c.flag_reason = reason
            c.flag_user_id = user_id
            return True

    def unflag_conversation(self, conv_id: str) -> bool:
        with get_db() as session:
            c = session.get(ConvModel, conv_id)
            if not c:
                return False
            c.flagged_at = None
            c.flag_reason = None
            c.flag_user_id = None
            return True

    def list_flagged_conversations(self) -> list[Conversation]:
        with get_db() as session:
            stmt = select(ConvModel).where(ConvModel.flagged_at.is_not(None)).order_by(ConvModel.flagged_at.desc())
            rows = session.scalars(stmt).all()
            return [
                Conversation(
                    id=c.id,
                    user_id=c.user_id,
                    title=c.title,
                    flagged_at=c.flagged_at,
                    flag_reason=c.flag_reason,
                    flag_user_id=c.flag_user_id,
                    created_at=c.created_at,
                    updated_at=c.updated_at,
                )
                for c in rows
            ]

    def get_active_knowledge_conversation(
        self, file_path: str, user_id: Optional[str] = None
    ) -> Optional[Conversation]:
        with get_db() as session:
            stmt = (
                select(ConvModel)
                .where(
                    ConvModel.conv_type == "knowledge",
                    ConvModel.file_path == file_path,
                    ConvModel.status == "active",
                )
                .order_by(ConvModel.updated_at.desc())
                .limit(1)
            )
            if user_id:
                stmt = stmt.where(ConvModel.user_id == user_id)

            c = session.scalars(stmt).first()
            if not c:
                return None

            return Conversation(
                id=c.id,
                user_id=c.user_id,
                title=c.title,
                session_id=c.session_id,
                engine_state=c.engine_state,
                conv_type=c.conv_type,
                file_path=c.file_path,
                status=c.status,
                messages=[],
                created_at=c.created_at,
                updated_at=c.updated_at,
            )

    def list_active_knowledge_conversations(self, readable: ColumnElement[bool]) -> list[Conversation]:
        with get_db() as session:
            models = session.scalars(
                select(ConvModel)
                .where(ConvModel.conv_type == "knowledge", ConvModel.status == "active", readable)
                .order_by(ConvModel.updated_at.desc())
            ).all()

            return [
                Conversation(
                    id=c.id,
                    user_id=c.user_id,
                    title=c.title,
                    session_id=c.session_id,
                    engine_state=c.engine_state,
                    conv_type=c.conv_type,
                    file_path=c.file_path,
                    status=c.status,
                    messages=[],
                    created_at=c.created_at,
                    updated_at=c.updated_at,
                )
                for c in models
            ]

    def get_running_conversation_ids(self, user_id: Optional[str] = None) -> list[str]:
        with get_db() as session:
            query = select(ConvModel.id).where(ConvModel.needs_response == 1)
            if user_id:
                # Why: NULL owner means legacy conversation visible to everyone (same rule as routes)
                query = query.where(or_(ConvModel.user_id == user_id, ConvModel.user_id.is_(None)))
            return list(session.scalars(query).all())

    def slack_thread_conversation(
        self, channel: str, thread_ts: str, user_id: str, private: bool = False
    ) -> tuple[str, bool]:
        """La conversation de ce fil Slack, ouverte pour cette personne si le fil n'en a pas ; et si elle est neuve."""
        try:
            return self.create_conversation(
                user_id=user_id, slack_thread=(channel, thread_ts), private=private
            ).id, True
        except IntegrityError:
            # Why: l'index unique du fil a refusé une seconde conversation : une autre mention vient de l'ouvrir.
            logger.info("Fil Slack déjà ouvert par une autre demande, conversation reprise")
            return self.slack_conversation(channel, thread_ts), False

    def invite_at_creation(self, conv_id: str, emails: list[str], added_by: str) -> None:
        """Fait membres d'une conversation qui vient de naître ceux qui y assistent déjà, sous une seule ligne du fil."""
        with get_db() as session:
            conv = lock_conversation(session, conv_id)
            invited = [e for e in dict.fromkeys(e.lower() for e in emails) if not access.is_member(conv, e)]
            # Why: ajoutés à l'instant de la création, c'est à cela que le panneau de partage les reconnaît.
            conv.memberships += [
                MemberModel(email=email, added_by=added_by.lower(), added_at=conv.created_at) for email in invited
            ]
            if invited:
                # Why: une seule ligne du fil pour tous, au lieu d'une par personne avant la première question.
                line = {"type": "member_joined", "role": "member_joined", "content": FROM_CHANNEL}
                session.add(MsgModel(conversation_id=conv.id, timestamp=conv.created_at, **line))

    def clear_slack_message(self, conv_id: str, message_ts: str) -> bool:
        """Oublie le message du bot à compléter si c'est encore celui-ci ; faux si un autre l'a remplacé."""
        with get_db() as session:
            cleared = session.execute(
                update(ConvModel)
                .where(ConvModel.id == conv_id, ConvModel.slack_message_ts == message_ts)
                .values(slack_message_ts=None, slack_question_id=None)
                .returning(ConvModel.id)
            )
            return cleared.first() is not None

    def slack_contexts(self, conv_id: str, since: int = 0) -> list[str]:
        """Les fils Slack gardés par une conversation à partir du message `since`, du plus ancien au plus récent."""
        with get_db() as session:
            stmt = select(MsgModel.content).where(
                MsgModel.conversation_id == conv_id, MsgModel.type == "slack_context", MsgModel.id >= since
            )
            return list(session.scalars(stmt.order_by(MsgModel.id)))

    def slack_conversation(self, channel: str, thread_ts: str) -> Optional[str]:
        """L'identifiant de la conversation ouverte depuis ce fil Slack, None s'il n'en a pas."""
        with get_db() as session:
            return session.scalar(
                select(ConvModel.id)
                .where(ConvModel.slack_channel == channel, ConvModel.slack_thread_ts == thread_ts)
                .order_by(ConvModel.created_at)
                .limit(1)
            )

    def slack_live_conversations(self) -> list[str]:
        """Les conversations venues de Slack à suivre : un message du bot y vit, des demandes attendent, ou sont à rendre."""
        with get_db() as session:
            unsettled = or_(ConvModel.slack_message_ts.is_not(None), ConvModel.pending_messages.is_not(None))
            stmt = select(ConvModel.id, ConvModel.slack_message_ts, ConvModel.pending_messages)
            found = session.execute(stmt.where(ConvModel.origin == "slack", unsettled)).all()
            return [
                conv_id
                for conv_id, live, pending in found
                if live or with_status(pending or [], "waiting") or any(e.get("slack") for e in pending or [])
            ]

    def turned_away(self, conv_id: str) -> list[dict]:
        """Retire et rend les mentions en attente de qui ne peut plus écrire dans la conversation."""
        with get_db() as session:
            c = lock_conversation(session, conv_id)
            if not c:
                return []
            pending = c.pending_messages or []
            others = [e for e in pending if e.get("slack") and not access.can_write(c, author_of(c, e))]
            if others:
                c.pending_messages = [e for e in c.pending_messages if e not in others] or None
            return others

    def update_conversation(self, conv_id: str, **kwargs) -> bool:
        allowed = {
            *("title", "session_id", "engine_state", "user_id", "status", "pr_url", "needs_response"),
            *("slack_channel", "slack_thread_ts", "slack_message_ts", "slack_question_id", "slack_locked", "access"),
        }
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        if not updates:
            return False

        with get_db() as session:
            c = session.get(ConvModel, conv_id)
            if not c:
                return False
            for k, v in updates.items():
                if k == "needs_response":
                    v = int(v)
                setattr(c, k, v)
            c.updated_at = utcnow()
            return True

    def get_engine_state(self, conv_id: str, backend: str) -> dict:
        """État d'un moteur : identifiant de sa session native, dernier message qu'il a vu et modèle imposé, s'il y en a un."""
        with get_db() as session:
            c = session.get(ConvModel, conv_id)
            if not c:
                return {"session_id": None, "seen_through": None, "model": None}
            entry = (c.engine_state or {}).get(backend)
            if entry is None:
                # Why: avant la migration multi-moteurs, la session du moteur principal vivait
                # dans conversations.session_id — on la reprend au lieu d'en ouvrir une neuve.
                if backend == config.AGENT_BACKEND:
                    return {"session_id": c.session_id, "seen_through": None, "model": None}
                return {"session_id": None, "seen_through": None, "model": None}
            return {key: entry.get(key) for key in ("session_id", "seen_through", "model")}

    def open_on_model(
        self, conv_id: str, backend: str, model: str, session_id: str, question_id: int, notice: str
    ) -> int | None:
        """Donne son modèle à une conversation dont aucun tour n'a joué et y écrit l'avis, dont il rend l'identifiant ; sinon rien."""
        with get_db() as session:
            c = lock_conversation(session, conv_id)
            # Why: Arrêter clôt le tour sous le même verrou ; l'avis ne s'écrit donc jamais sous « Interrompu ».
            turn = open_turn(session, conv_id) if c else None
            # Why: un premier tour tué net laisse sa réponse dans le fil sans avoir gardé d'état du moteur.
            begun = select(MsgModel.id).where(
                MsgModel.conversation_id == conv_id,
                MsgModel.id != question_id,
                func.coalesce(MsgModel.type, MsgModel.role).in_(("user", "assistant", "tool_use", "tool_result")),
            )
            if not turn or turn.question_id != question_id or c.engine_state or session.scalar(begun.limit(1)):
                return None
            c.engine_state = {backend: {"session_id": session_id, "model": model}}
            return insert_message(session, c, "model_notice", notice).id

    def rewrite_model_notice(self, conv_id: str, question_id: int, notice: str) -> None:
        """Réécrit l'avis de modèle écrit sous cette question ; celui d'une question plus ancienne ne change pas."""
        with get_db() as session:
            session.execute(
                update(MsgModel)
                .where(MsgModel.conversation_id == conv_id, MsgModel.id > question_id, MsgModel.type == "model_notice")
                .values(content=notice)
            )

    def set_engine_state(
        self,
        conv_id: str,
        backend: str,
        *,
        session_id: Optional[str] = None,
        seen_through: Optional[int] = None,
    ) -> bool:
        with get_db() as session:
            c = session.get(ConvModel, conv_id)
            if not c:
                return False
            state = dict(c.engine_state or {})
            entry = dict(state.get(backend) or {})
            if session_id is not None:
                entry["session_id"] = session_id
            if seen_through is not None:
                entry["seen_through"] = seen_through
            state[backend] = entry
            c.engine_state = state
            c.updated_at = utcnow()
            return True

    def update_conversation_usage(
        self,
        conv_id: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_creation_tokens: int = 0,
        cache_read_tokens: int = 0,
        backend: Optional[str] = None,
        extra: Optional[dict] = None,
    ) -> bool:
        extra_json = json.dumps(extra) if extra else None
        with get_db() as session:
            c = session.get(ConvModel, conv_id)
            if not c:
                return False
            c.usage_input_tokens = input_tokens
            c.usage_output_tokens = output_tokens
            c.usage_cache_creation_tokens = cache_creation_tokens
            c.usage_cache_read_tokens = cache_read_tokens
            if backend is not None:
                c.usage_backend = backend
            c.usage_extra = extra_json
            c.updated_at = utcnow()
            return True

    def insert_usage_event(
        self,
        conversation_id: str,
        cli_message_id: Optional[str],
        timestamp: datetime,
        model: Optional[str],
        backend: str,
        usage: dict,
        kind: str = "turn",
    ) -> None:
        cache_creation = usage.get("cache_creation") or {}
        cc_5m = cache_creation.get("ephemeral_5m_input_tokens")
        cc_1h = cache_creation.get("ephemeral_1h_input_tokens")
        if cc_5m is None and cc_1h is None:
            cc_5m = usage.get("cache_creation_input_tokens", 0) or 0
            cc_1h = 0
        else:
            cc_5m = cc_5m or 0
            cc_1h = cc_1h or 0
        server_tool_use = usage.get("server_tool_use") or {}
        input_tokens = usage.get("input_tokens", 0) or 0
        output_tokens = usage.get("output_tokens", 0) or 0
        cache_read = usage.get("cache_read_input_tokens", 0) or 0
        with get_db() as session:
            session.add(
                UsageEventModel(
                    conversation_id=conversation_id,
                    cli_message_id=cli_message_id,
                    timestamp=timestamp,
                    kind=kind,
                    model=model,
                    backend=backend,
                    service_tier=usage.get("service_tier"),
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cache_creation_5m_tokens=cc_5m,
                    cache_creation_1h_tokens=cc_1h,
                    cache_read_tokens=cache_read,
                    web_search_requests=server_tool_use.get("web_search_requests", 0) or 0,
                    web_fetch_requests=server_tool_use.get("web_fetch_requests", 0) or 0,
                    raw=usage,
                )
            )
            c = session.get(ConvModel, conversation_id)
            if c is not None:
                c.usage_input_tokens = (c.usage_input_tokens or 0) + input_tokens
                c.usage_output_tokens = (c.usage_output_tokens or 0) + output_tokens
                c.usage_cache_creation_tokens = (c.usage_cache_creation_tokens or 0) + cc_5m + cc_1h
                c.usage_cache_read_tokens = (c.usage_cache_read_tokens or 0) + cache_read
                c.usage_backend = backend
                if usage.get("service_tier"):
                    c.usage_extra = json.dumps({"service_tier": usage["service_tier"]})
                c.updated_at = utcnow()

    def delete_conversation(self, conv_id: str) -> bool:
        with get_db() as session:
            c = session.get(ConvModel, conv_id)
            if not c:
                return False
            reports = session.scalars(select(ReportModel).where(ReportModel.conversation_id == conv_id)).all()
            report_ids = [r.id for r in reports]
            for r in reports:
                session.delete(r)
            session.delete(c)
        for report_id in report_ids:
            self.remove_favorites_for_item("report", str(report_id))
        self.remove_favorites_for_item("conversation", conv_id)
        return True

    def add_message(
        self,
        conv_id: str,
        type: str,
        content: str,
    ) -> Optional[Message]:
        """Add a message to a conversation. Returns the message with ID."""
        with get_db() as session:
            c = session.get(ConvModel, conv_id)
            if not c:
                return None
            return insert_message(session, c, type, content)

    def start_turn(
        self,
        conv_id: str,
        content: str,
        author: str | None = None,
        from_slack: bool = False,
        dashboard: str | None = None,
    ) -> Optional[Message]:
        """Passe la conversation en cours, au nom de `author`, et y ajoute la question ; None si un tour y tourne."""
        with get_db() as session:
            c = lock_conversation(session, conv_id)
            # Why: le réglage a pu changer depuis que la route l'a lu ; il est jugé ici, sous le verrou.
            turn = claim_turn(session, c, author) if c and access.can_write(c, author or c.user_id) else None
            if turn is None:
                return None
            take_back(c, author, from_slack)
            question = insert_message(session, c, "user", content, author)
            turn.question_id = question.id
            if dashboard:
                insert_message(session, c, "dashboard_context", dashboard)
            return question

    def next_turn(self, conv_id: str) -> Optional[Turn]:
        """Ouvre, si rien n'y tourne, le tour des messages en tête de file, prêt à jouer."""
        with get_db() as session:
            c = lock_conversation(session, conv_id)
            group = head_run(c) if c else []
            turn = claim_turn(session, c, group[0].get("author")) if group else None
            return depart(session, c, turn, group) if turn else None

    def restart_turn(self, conv_id: str, question_id: int, author: str | None) -> bool | None:
        """Ouvre un tour pour rejouer la question d'`author` ; faux si un tour y tourne, None s'il ne peut plus écrire."""
        with get_db() as session:
            c = lock_conversation(session, conv_id)
            # Why: le réglage a pu changer depuis que la route l'a lu ; il est jugé ici, sous le verrou.
            if c and not access.can_write(c, author):
                return None
            turn = claim_turn(session, c, author) if c else None
            if turn is None:
                return False
            turn.question_id = question_id
            return True

    def queue_message(
        self, conv_id: str, content: str, author: str | None = None, dashboard: str | None = None, **slack: str
    ) -> Optional[list[dict]]:
        """Met en attente le message de `author`, avec le fil d'une mention Slack ; None si aucun tour ne tourne."""
        with get_db() as session:
            c = lock_conversation(session, conv_id)
            # Why: seule la fin d'un tour fait partir la file ; sans tour en cours, un message attendrait pour toujours.
            if not c or not c.needs_response:
                return None
            if not access.can_write(c, author or c.user_id):
                return None
            take_back(c, author, bool(slack))
            # Why: qui écrit devient membre dès que son message est pris, pour qu'un réglage resserré pendant
            # qu'il attend ne le lui rende pas.
            if author:
                join(session, c, author)
            entry = {
                "id": uuid.uuid4().hex,
                "content": content,
                "status": "waiting",
                "created_at": utcnow().isoformat(),
                **({"author": author} if author else {}),
                **({"dashboard": dashboard} if dashboard else {}),
                **slack,
            }
            c.pending_messages = [*(c.pending_messages or []), entry]
            return page_entries(c.pending_messages, "waiting", author or c.user_id, c.user_id)

    def close_turn(
        self,
        conv_id: str,
        outcome: str,
        turn_id: int | None = None,
        note: str | None = None,
        question_id: int | None = None,
        untracked: bool = False,
    ) -> Optional[Closed]:
        """Clôt le tour en cours, s'il est bien `turn_id`, celui de `question_id`, ou sans ligne avec `untracked`."""
        # Why: une fin propre ouvre le tour des messages en tête de file, au nom de leur auteur, comme le fait un
        # tour refusé à qui ne peut plus écrire ; toute autre rend chaque message à son auteur. `note` s'écrit dans
        # le fil dans la même transaction.
        with get_db() as session:
            c = lock_conversation(session, conv_id)
            turn = open_turn(session, conv_id) if c else None
            # Why: un tour déjà clos par un autre (Arrêter, le balayage) ne se clôt pas deux fois : celui qui
            # arrive après ne doit ni libérer ni faire partir la file du tour qui a pu s'ouvrir depuis.
            if not c or not (turn or c.needs_response) or (turn_id is not None and turn_id != (turn and turn.id)):
                return None
            # Why: Arrêter vise le tour que la page montrait ; s'il vient de finir, celui qui l'a suivi n'est pas à arrêter.
            if turn and question_id is not None and turn.question_id != question_id:
                return None
            # Why: le balayage libère une conversation de l'ancien code, sans ligne de tour, qu'il a vue un instant
            # plus tôt ; un tour ouvert depuis n'est pas le sien.
            if turn and untracked:
                return None
            if turn:
                # Why: clos par un autre que le processus qui le joue (Arrêter, le balayage), un tour en cours garde
                # son moteur quelques secondes. Sans date de fin, il retient le tour suivant de la conversation
                # (`take_turn`) jusqu'à ce que ce processus l'ait lâché (`release_turn`) ou se soit tu : un processus
                # mort ne bat plus et ne retient rien, un processus seulement muet se remet à battre.
                held = turn.status == "running" and (turn_id is None or outcome == LOST)
                turn.status, turn.outcome, turn.prompt = "done", outcome, None
                turn.ended_at = None if held else utcnow()
                session.flush()
            pending = c.pending_messages or []
            waiting = with_status(pending, "waiting")
            flush = outcome in (CLEAN, EMPTY, REFUSED)
            # Why: le message de qui ne peut plus écrire, du site ou de Slack, lui est rendu : resté en attente, il
            # partirait plus tard, après des messages plus récents, si le droit d'écrire lui revenait.
            kept = sendable(c) if flush else []
            handed = [{**e, "status": "returned"} for e in waiting if e not in kept]
            c.pending_messages = [*with_status(pending, "returned"), *handed, *kept] or None
            if note:
                # Why: la page lit d'un trait les messages de l'agent qui se suivent ; collée à un bloc de code ou à un
                # tableau, la note en ferait partie ; la réponse d'une question relancée la suit de même.
                insert_message(session, c, "assistant", f"\n\n{note}\n\n")
            group = head_run(c) if flush else []
            # Why: un seul endroit ouvre le tour suivant, du site comme de Slack ; le suivi Slack n'a plus qu'à
            # poser dans le fil le message du tour qu'il voit s'ouvrir.
            if group:
                author = group[0].get("author")
                c.turn_user = author
                # Why: la trace d'une demande suit les tours de la personne qui l'a faite, pas ceux d'une autre.
                same = turn and (turn.user_email or "").lower() == author_of(c, group[0])
                following = begin_turn(session, c, author, turn.trace_headers if same else None)
                return Closed(turn and turn.id, depart(session, c, following, group))
            c.needs_response = 0
            c.updated_at = utcnow()
            return Closed(turn and turn.id)

    def take_queued(self, conv_id: str, entry_id: str, reader: str | None = None) -> Optional[str]:
        """Retire un message en attente ou rendu et donne son texte à `reader`, son auteur ; sans lui, à Slack."""
        with get_db() as session:
            c = lock_conversation(session, conv_id)
            if not c:
                return None
            pending = c.pending_messages or []
            # Why: la page ne retire que les messages de qui la lit ; une mention Slack en attente n'est rendue qu'à Slack.
            mine = [e for e in pending if e.get("slack")]
            if reader is not None:
                mine = [e for s in ("waiting", "returned") for e in page_entries(pending, s, reader, c.user_id)]
            entry = next((e for e in mine if e["id"] == entry_id), None)
            if entry is None:
                return None
            c.pending_messages = [e for e in pending if e is not entry] or None
            unjoin(session, c, author_of(c, entry))
            return entry["content"]

    def ack_returned(self, conv_id: str, entry_ids: list[str], reader: str) -> list[dict]:
        """Oublie les messages rendus à `reader` qu'il demande, et les donne : un seul onglet les remet dans sa barre."""
        with get_db() as session:
            c = lock_conversation(session, conv_id)
            if not c:
                return []
            pending = c.pending_messages or []
            taken = [e for e in page_entries(pending, "returned", reader, c.user_id) if e["id"] in entry_ids]
            if taken:
                c.pending_messages = [e for e in pending if e not in taken] or None
                unjoin(session, c, reader)
            return taken

    def pending_messages(self, conv_id: str) -> list[dict]:
        with get_db() as session:
            return session.scalar(select(ConvModel.pending_messages).where(ConvModel.id == conv_id)) or []

    def others_waiting(self, conv_id: str, reader: str | None) -> list[dict]:
        """Les autres personnes dont des messages partiront, sans leur texte : leur nom et combien, dans l'ordre d'arrivée."""
        with get_db() as session:
            c = session.get(ConvModel, conv_id)
            counts = Counter(author_of(c, e) for e in (sendable(c) if c else []))
            counts.pop((reader or "").lower(), None)
            names = dict(
                session.execute(select(UserModel.email, UserModel.name).where(UserModel.email.in_(counts))).all()
            )
            return [{"name": names.get(who) or who.split("@")[0], "count": count} for who, count in counts.items()]

    def last_user_message_id(self, conv_id: str) -> int:
        """Id de la dernière question de la conversation, 0 sans question."""
        with get_db() as session:
            last = session.scalar(
                select(func.max(MsgModel.id)).where(MsgModel.conversation_id == conv_id, MsgModel.type == "user")
            )
            return last or 0

    def update_message(self, message_id: int, content: str) -> bool:
        with get_db() as session:
            m = session.get(MsgModel, message_id)
            if not m:
                return False
            m.content = redact(content)
            return True

    def get_messages(
        self,
        conv_id: str,
        types: Optional[list[str]] = None,
        limit: Optional[int] = None,
    ) -> list[Message]:
        with get_db() as session:
            stmt = select(MsgModel).where(MsgModel.conversation_id == conv_id)

            if types:
                stmt = stmt.where(func.coalesce(MsgModel.type, MsgModel.role).in_(types))

            stmt = stmt.order_by(MsgModel.timestamp)

            if limit:
                stmt = stmt.limit(limit)

            models = session.scalars(stmt).all()
            return [model_to_message(m) for m in models]

    def get_thread_messages(self, conv_id: str, since: int = 0) -> list[tuple[int, str, str]]:
        """Chaque message d'une conversation à partir de `since` (id, type, texte), sans le texte des résultats d'outils."""
        with get_db() as session:
            kind = func.coalesce(MsgModel.type, MsgModel.role)
            # Why: la page ne lit d'un résultat que ses appels d'API ; les autres, des mégaoctets, restent en base.
            unread = (kind == "tool_result") & ~MsgModel.content.contains('"api_calls"')
            content = case((unread, ""), else_=MsgModel.content)
            stmt = select(MsgModel.id, kind, content).where(MsgModel.conversation_id == conv_id, MsgModel.id >= since)
            return [tuple(row) for row in session.execute(stmt.order_by(MsgModel.timestamp, MsgModel.id))]

    def get_thread_details(self, conv_id: str) -> dict[int, tuple[datetime, str | None, str | None]]:
        """Pour chaque message que le fil montre : sa date, l'adresse de son auteur et le nom qu'on lui connaît."""
        with get_db() as session:
            kind = func.coalesce(MsgModel.type, MsgModel.role)
            stmt = (
                select(MsgModel.id, MsgModel.timestamp, MsgModel.author_email, UserModel.name)
                .outerjoin(UserModel, UserModel.email == MsgModel.author_email)
                .where(MsgModel.conversation_id == conv_id)
                .where(kind.in_((*THREAD_KINDS, *MEMBER_LINES)))
                .order_by(MsgModel.timestamp, MsgModel.id)
            )
            return {row.id: tuple(row[1:]) for row in session.execute(stmt)}

    def get_message_kinds(self, conv_id: str) -> list[tuple[int, str]]:
        """Chaque message d'une conversation, dans l'ordre : son identifiant et son type."""
        with get_db() as session:
            kind = func.coalesce(MsgModel.type, MsgModel.role)
            stmt = select(MsgModel.id, kind).where(MsgModel.conversation_id == conv_id)
            return [tuple(row) for row in session.execute(stmt.order_by(MsgModel.timestamp, MsgModel.id))]

    def get_message(self, conv_id: str, message_id: int) -> Optional[Message]:
        with get_db() as session:
            m = session.scalars(
                select(MsgModel).where(MsgModel.conversation_id == conv_id, MsgModel.id == message_id)
            ).first()
            return model_to_message(m) if m else None

    def get_messages_since(self, conv_id: str, after_id: int) -> list[Message]:
        with get_db() as session:
            models = session.scalars(
                select(MsgModel)
                .where(MsgModel.conversation_id == conv_id, MsgModel.id > after_id)
                .order_by(MsgModel.id)
            ).all()
            return [model_to_message(m) for m in models]

    def get_last_message_role(self, conversation_id: str) -> Optional[str]:
        """Le type du dernier message, sans ce qui accompagne une question (lignes des membres, tableaux de bord, carte de mémoire, avis de modèle)."""
        with get_db() as session:
            m = session.scalars(
                select(MsgModel)
                .where(
                    MsgModel.conversation_id == conversation_id,
                    MsgModel.type.not_in((
                        *MEMBER_LINES,
                        "dashboard_context",
                        "dashboard_target",
                        "memory_proposal",
                        "model_notice",
                    )),
                )
                .order_by(MsgModel.id.desc())
                .limit(1)
            ).first()
            if not m:
                return None
            return m.type or m.role

    def left_unanswered(self, conv_id: str) -> bool:
        """Vrai si la dernière question est restée sans suite, ou si son tour a fini sur un échec : à rejouer."""
        return self.get_last_message_role(conv_id) == "user" or self.ended_to_retry(conv_id)
