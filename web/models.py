"""SQLAlchemy models — single source of truth for the database schema."""

from datetime import date, datetime

import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import UserDefinedType


class Base(DeclarativeBase):
    pass


class Vector(UserDefinedType):
    cache_ok = True

    def __init__(self, dimensions):
        self.dimensions = dimensions

    def get_col_spec(self, **kw):
        return f"vector({self.dimensions})"


# Why: une colonne qui porte l'adresse d'une personne le déclare ; le renommage d'une adresse les lit ici.
EMAIL = {"email": True}


class User(Base):
    """Une personne venue par le site ou par Slack ; les colonnes d'adresse ne s'y réfèrent pas par clé étrangère."""

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(Text, primary_key=True, info=EMAIL)
    name: Mapped[str | None] = mapped_column(Text)
    slack_id: Mapped[str | None] = mapped_column(Text, unique=True)
    # Why: vides pour une personne qu'on connaît sans qu'elle soit jamais venue (ajoutée depuis un fil Slack).
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    title: Mapped[str | None] = mapped_column(Text)
    session_id: Mapped[str | None] = mapped_column(Text)
    engine_state: Mapped[dict | None] = mapped_column(JSONB)
    pending_messages: Mapped[list | None] = mapped_column(JSONB)
    conv_type: Mapped[str] = mapped_column(Text, default="exploration")
    file_path: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="active")
    pr_url: Mapped[str | None] = mapped_column(Text)
    forked_from: Mapped[str | None] = mapped_column(Text)
    usage_input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    usage_output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    usage_cache_creation_tokens: Mapped[int] = mapped_column(Integer, default=0)
    usage_cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    usage_backend: Mapped[str | None] = mapped_column(Text)
    usage_extra: Mapped[str | None] = mapped_column(Text)
    pinned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pinned_label: Mapped[str | None] = mapped_column(Text)
    flagged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    flag_reason: Mapped[str | None] = mapped_column(Text)
    flag_user_id: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    needs_response: Mapped[int] = mapped_column(Integer, default=0)
    # Why: une conversation ouverte depuis Slack garde son fil, et le message du bot à compléter tant qu'il vit.
    origin: Mapped[str] = mapped_column(Text, nullable=False, default="web", server_default="web")
    slack_channel: Mapped[str | None] = mapped_column(Text)
    slack_thread_ts: Mapped[str | None] = mapped_column(Text)
    slack_message_ts: Mapped[str | None] = mapped_column(Text)
    # Why: le message qui vit dans le fil appartient au tour d'une question ; un suivi relancé repart de celle-là.
    slack_question_id: Mapped[int | None] = mapped_column(Integer)
    # Why: dès que sa propriétaire y écrit depuis le site, une conversation venue de Slack ne prend plus que ses demandes.
    slack_locked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    # Why: qui lit et qui écrit, jugé par web.access : restricted, shared (tout le monde lit) ou open (tout le monde écrit).
    access: Mapped[str] = mapped_column(Text, nullable=False, default="shared", server_default="shared")
    # Why: un tour se joue au nom de qui l'a demandé ; sans valeur, de la propriétaire de la conversation.
    turn_user: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    messages: Mapped[list["Message"]] = relationship(back_populates="conversation", cascade="all, delete-orphan")
    memberships: Mapped[list["ConversationMember"]] = relationship(cascade="all, delete-orphan")

    @property
    def members(self) -> list[str]:
        """Les adresses de ses membres, sans sa propriétaire : la forme que lit web.access."""
        return [m.email for m in self.memberships]

    __table_args__ = (
        Index("idx_conversations_updated", "updated_at"),
        # Why: un fil Slack n'a qu'une conversation ; deux mentions simultanées ne peuvent pas en ouvrir deux.
        Index(
            "idx_conversations_slack_thread",
            "slack_channel",
            "slack_thread_ts",
            unique=True,
            postgresql_where=text("slack_thread_ts IS NOT NULL"),
        ),
        Index("idx_conversations_type_status", "conv_type", "status"),
        Index("idx_conversations_user_updated", "user_id", "updated_at"),
        Index("idx_conversations_needs_response", "needs_response", postgresql_where="needs_response = 1"),
        Index("idx_conversations_flagged", "flagged_at", postgresql_where="flagged_at IS NOT NULL"),
        CheckConstraint("access IN ('restricted', 'shared', 'open')", name="ck_conversations_access"),
    )


class ConversationMember(Base):
    """Une personne ajoutée à une conversation, ou qui y a écrit : elle y écrit, et la lit quand elle est restreinte."""

    __tablename__ = "conversation_members"

    conversation_id: Mapped[str] = mapped_column(
        Text, ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    email: Mapped[str] = mapped_column(Text, primary_key=True, info=EMAIL)
    # Why: qui l'a ajoutée ; elle-même quand elle est entrée en écrivant dans une conversation ouverte.
    added_by: Mapped[str] = mapped_column(Text, nullable=False, info=EMAIL)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("idx_conversation_members_email", "email"),)


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(Text, ForeignKey("conversations.id"), nullable=False)
    type: Mapped[str | None] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    raw_events: Mapped[str | None] = mapped_column(Text)
    # Why: qui a écrit un message d'utilisateur ; vide pour l'agent et les outils, et quand l'auteur est inconnu.
    author_email: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Why: un message parti de la file d'attente a été écrit pendant un tour, avant d'en avoir lu la fin ; NULL sinon.
    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")

    __table_args__ = (
        Index("idx_messages_conversation", "conversation_id"),
        Index("idx_messages_conv_id", "conversation_id", "id"),
        Index(
            "idx_messages_fts",
            text(
                r"to_tsvector('french'::regconfig, CASE WHEN type = 'slack_context' THEN regexp_re"
                r"place(left(content, 100000), '\\[nrt]', ' ', 'g') ELSE left(content, 100000) END)"
            ),
            postgresql_using="gin",
            postgresql_where=text("type IN ('user', 'assistant', 'slack_context')"),
        ),
    )


class Turn(Base):
    __tablename__ = "turns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        Text, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    user_email: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    question_id: Mapped[int | None] = mapped_column(Integer)
    prompt: Mapped[str | None] = mapped_column(Text)
    trace_headers: Mapped[dict | None] = mapped_column(JSONB)
    # opening (réservé, demande à venir), pending (prêt à jouer), running, done
    status: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str | None] = mapped_column(Text)
    worker: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        # Why: un seul tour ouvert par conversation, garanti par la base et non par la mémoire d'un processus.
        Index("uq_turns_open", "conversation_id", unique=True, postgresql_where=text("status <> 'done'")),
        Index("idx_turns_open_status", "status", "id", postgresql_where=text("status <> 'done'")),
        Index("idx_turns_conversation", "conversation_id", "id"),
    )


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str | None] = mapped_column(Text)
    website: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[str | None] = mapped_column(Text)
    original_query: Mapped[str | None] = mapped_column(Text)
    source_conversation_id: Mapped[str | None] = mapped_column(Text)
    user_id: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    version: Mapped[int] = mapped_column(Integer, default=1)
    archived: Mapped[int] = mapped_column(Integer, default=0)
    notion_url: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    conversation_id: Mapped[str | None] = mapped_column(Text)
    message_id: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (Index("idx_reports_updated", "updated_at"),)


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    # Why: clé de synchro Notion — un renommage de slug reste un UPDATE, les assignations survivent.
    notion_page_id: Mapped[str | None] = mapped_column(Text, unique=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # Why: terme proposé depuis l'app — utilisable tout de suite, mais hors prompt du tagueur
    # tant qu'un humain ne l'a pas promu dans Notion.
    pending: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    __table_args__ = (
        Index("idx_tags_type", "type"),
        Index("idx_tags_pending", "pending", postgresql_where=text("pending")),
    )


class TagImplication(Base):
    """Un tag en implique un autre : poser `siae` vaut aussi `solutions-structurees`."""

    __tablename__ = "tag_implications"

    tag_id: Mapped[int] = mapped_column(Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    implies_tag_id: Mapped[int] = mapped_column(Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)

    __table_args__ = (Index("idx_tag_implications_tag", "tag_id"),)


class TagSyncState(Base):
    """Ligne unique : état de la dernière synchro du vocabulaire depuis Notion."""

    __tablename__ = "tag_sync_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str | None] = mapped_column(Text)
    last_error: Mapped[str | None] = mapped_column(Text)
    term_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


class ConversationTag(Base):
    __tablename__ = "conversation_tags"

    conversation_id: Mapped[str] = mapped_column(
        Text, ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    tag_id: Mapped[int] = mapped_column(Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)

    __table_args__ = (
        Index("idx_conversation_tags_conv", "conversation_id"),
        Index("idx_conversation_tags_tag", "tag_id"),
    )


class ReportTag(Base):
    __tablename__ = "report_tags"

    report_id: Mapped[int] = mapped_column(Integer, ForeignKey("reports.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)

    __table_args__ = (
        Index("idx_report_tags_report", "report_id"),
        Index("idx_report_tags_tag", "tag_id"),
    )


class Dashboard(Base):
    __tablename__ = "dashboards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    website: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)
    first_author_email: Mapped[str] = mapped_column(Text, nullable=False, info=EMAIL)
    created_in_conversation_id: Mapped[str | None] = mapped_column(Text)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_api_access: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_cron: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_persistence: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cron_schedule: Mapped[str] = mapped_column(Text, nullable=False, server_default="0 6 * * *")
    cron_timeout: Mapped[int] = mapped_column(Integer, nullable=False, server_default="300")
    cron_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    obfuscate_variants: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DashboardTag(Base):
    __tablename__ = "dashboard_tags"

    dashboard_slug: Mapped[str] = mapped_column(
        Text, ForeignKey("dashboards.slug", ondelete="CASCADE"), primary_key=True
    )
    tag_id: Mapped[int] = mapped_column(Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)

    __table_args__ = (
        Index("idx_dashboard_tags_slug", "dashboard_slug"),
        Index("idx_dashboard_tags_tag", "tag_id"),
    )


class JobTag(Base):
    """Tag posé sur un pipeline du service de jobs, qui ne stocke aucune métadonnée éditable."""

    __tablename__ = "job_tags"

    pipeline_id: Mapped[str] = mapped_column(Text, primary_key=True)
    tag_id: Mapped[int] = mapped_column(Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)

    __table_args__ = (Index("idx_job_tags_tag", "tag_id"),)


class DashboardVariant(Base):
    __tablename__ = "dashboard_variants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dashboard_slug: Mapped[str] = mapped_column(Text, ForeignKey("dashboards.slug", ondelete="CASCADE"), nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    token: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (UniqueConstraint("dashboard_slug", "key", name="uq_dashboard_variants_slug_key"),)


class DashboardPublication(Base):
    __tablename__ = "dashboard_publications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dashboard_slug: Mapped[str] = mapped_column(Text, ForeignKey("dashboards.slug", ondelete="CASCADE"), nullable=False)
    publication_id: Mapped[str] = mapped_column(Text, nullable=False)
    environment: Mapped[str] = mapped_column(Text, nullable=False)
    published_by: Mapped[str] = mapped_column(Text, nullable=False, info=EMAIL)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    unpublished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snapshot_has_cron: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    refresh_paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_successful_refresh_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_refresh_status: Mapped[str | None] = mapped_column(Text)
    last_refresh_error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("idx_dashboard_publications_slug", "dashboard_slug"),
        Index(
            "idx_dashboard_publications_refreshable",
            "snapshot_has_cron",
            "unpublished_at",
            "refresh_paused_at",
        ),
        UniqueConstraint("publication_id", name="uq_dashboard_publications_publication_id"),
    )


class UploadedFile(Base):
    __tablename__ = "uploaded_files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str | None] = mapped_column(Text, ForeignKey("conversations.id", ondelete="CASCADE"))
    user_id: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    original_filename: Mapped[str] = mapped_column(Text, nullable=False)
    stored_filename: Mapped[str] = mapped_column(Text, nullable=False)
    storage_path: Mapped[str] = mapped_column(Text, nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False)
    mime_type: Mapped[str | None] = mapped_column(Text)
    sha256_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_text: Mapped[bool] = mapped_column(Boolean, default=False)
    av_scanned: Mapped[bool] = mapped_column(Boolean, default=False)
    av_clean: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        Index("idx_uploaded_files_conversation", "conversation_id"),
        Index("idx_uploaded_files_hash", "sha256_hash"),
        Index("idx_uploaded_files_user", "user_id"),
    )


class CronRun(Base):
    __tablename__ = "cron_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_slug: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, nullable=False)
    output: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    trigger: Mapped[str] = mapped_column(Text, nullable=False, default="scheduled")
    batch_run_id: Mapped[int | None] = mapped_column(ForeignKey("cron_batch_runs.id", ondelete="SET NULL"))

    # Why: get_last_runs lit le dernier run par slug (DISTINCT ON … started_at DESC) — un btree ASC
    # oblige Postgres à trier ; la migration a1b2c3d4e5f6 avait perdu ce DESC du schéma initial.
    __table_args__ = (Index("idx_cron_runs_slug_started", "app_slug", text("started_at DESC")),)


class CronBatchRun(Base):
    """Un passage d'un lot : resté `running`, c'est un conteneur tué avant d'avoir écrit sa fin."""

    __tablename__ = "cron_batch_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, nullable=False)


class CronTaskState(Base):
    """État d'activation d'une tâche système. Le front-matter de CRON.md n'est plus qu'un défaut."""

    __tablename__ = "cron_task_states"

    slug: Mapped[str] = mapped_column(Text, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FacadeAuditState(Base):
    """Dernier ensemble de TDB signalés hors façade : seule une variation relance l'alerte."""

    __tablename__ = "facade_audit_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slugs: Mapped[list] = mapped_column(JSONB, nullable=False)
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Agent(Base):
    """Un agent créé après confirmation : sa configuration pdi.agent/1, son job et son propriétaire."""

    __tablename__ = "agents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    pipeline_id: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    owner_email: Mapped[str] = mapped_column(Text, nullable=False, info=EMAIL)
    changeset_id: Mapped[str] = mapped_column(Text, nullable=False)
    cursors: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AgentProposal(Base):
    """Ce qui attend un oui dans un message ultérieur : création, modification, retrait, lancement, retour, approbation."""

    __tablename__ = "agent_proposals"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    agent_slug: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    conversation_id: Mapped[str] = mapped_column(Text, nullable=False)
    after_message_id: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    decided_by: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("idx_agent_proposals_slug_action", "agent_slug", "action", "status"),)


class AgentRun(Base):
    """Un run du job d'un agent, de son lancement à sa collecte ; un refus est un état, pas une exception."""

    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), nullable=False)
    pipeline_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    subagent_calls: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    files_written: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    launched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    collected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("idx_agent_runs_status", "status"),)


class AgentDelivery(Base):
    """Une production d'un run, ou le digest d'un run vers une destination (rank nul) ; prise une seule fois à l'envoi."""

    __tablename__ = "agent_deliveries"
    # Why: the text column shadows sqlalchemy.text in this class body, hence sa.text below.

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False)
    rank: Mapped[int | None] = mapped_column(Integer)
    destination: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str | None] = mapped_column(Text)
    labels: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=sa.text("'[]'::jsonb"))
    subagent_steps: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=sa.text("'[]'::jsonb"))
    subagent_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    digest_id: Mapped[int | None] = mapped_column(ForeignKey("agent_deliveries.id", ondelete="SET NULL"))
    notion_page_id: Mapped[str | None] = mapped_column(Text)
    notion_page_url: Mapped[str | None] = mapped_column(Text)
    file_version: Mapped[int | None] = mapped_column(Integer)
    approved_by: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("run_id", "rank", name="uq_agent_deliveries_run_rank"),
        # Why: NULL ranks never collide in a unique constraint; this index keeps one digest per run and destination.
        Index(
            "uq_agent_deliveries_run_digest",
            "run_id",
            "destination",
            unique=True,
            postgresql_where=sa.text("rank IS NULL"),
        ),
        Index("idx_agent_deliveries_status", "status"),
    )


class AgentFileVersion(Base):
    """Une version d'un fichier d'un agent ; rien ne s'efface, un retour écrit une version nouvelle."""

    __tablename__ = "agent_file_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    origin: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (UniqueConstraint("agent_id", "name", "version", name="uq_agent_file_versions_version"),)


class PinnedItem(Base):
    __tablename__ = "pinned_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_type: Mapped[str] = mapped_column(Text, nullable=False)
    item_id: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str | None] = mapped_column(Text)
    pinned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (UniqueConstraint("item_type", "item_id"),)


class UserFavorite(Base):
    __tablename__ = "user_favorites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(Text, nullable=False, info=EMAIL)
    item_type: Mapped[str] = mapped_column(Text, nullable=False)
    item_id: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        UniqueConstraint("user_id", "item_type", "item_id"),
        Index("idx_user_favorites_user", "user_id", "position"),
    )


class MatomoBaseline(Base):
    __tablename__ = "matomo_baselines"

    site_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    month: Mapped[str] = mapped_column(Text, primary_key=True)
    visitors: Mapped[int | None] = mapped_column(Integer)
    visits: Mapped[int | None] = mapped_column(Integer)
    daily_avg_visitors: Mapped[int | None] = mapped_column(Integer)
    daily_avg_visits: Mapped[int | None] = mapped_column(Integer)
    bounce_rate: Mapped[str | None] = mapped_column(Text)
    actions_per_visit: Mapped[float | None] = mapped_column(Integer)
    avg_time_on_site: Mapped[int | None] = mapped_column(Integer)
    user_types: Mapped[dict | None] = mapped_column(JSONB)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())


class MatomoDimension(Base):
    __tablename__ = "matomo_dimensions"

    site_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dimension_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    scope: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())


class MatomoSegment(Base):
    __tablename__ = "matomo_segments"

    site_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    definition: Mapped[str | None] = mapped_column(Text)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())


class MatomoEvent(Base):
    __tablename__ = "matomo_events"

    site_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    reference_month: Mapped[str] = mapped_column(Text, primary_key=True)
    event_count: Mapped[int] = mapped_column(Integer, default=0)
    visit_count: Mapped[int] = mapped_column(Integer, default=0)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())


class MetabaseCard(Base):
    __tablename__ = "metabase_cards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    instance: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    collection_id: Mapped[int | None] = mapped_column(Integer)
    dashboard_id: Mapped[int | None] = mapped_column(Integer)
    dashboard_name: Mapped[str | None] = mapped_column(Text)
    topic: Mapped[str | None] = mapped_column(Text)
    sql_query: Mapped[str | None] = mapped_column(Text)
    tables_json: Mapped[str | None] = mapped_column(Text)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (
        Index("idx_metabase_cards_topic", "instance", "topic"),
        Index("idx_metabase_cards_dashboard", "instance", "dashboard_id"),
    )


class MetabaseDashboard(Base):
    __tablename__ = "metabase_dashboards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    instance: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    topic: Mapped[str | None] = mapped_column(Text)
    pilotage_url: Mapped[str | None] = mapped_column(Text)
    collection_id: Mapped[int | None] = mapped_column(Integer)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())


class UsageEvent(Base):
    __tablename__ = "usage_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str | None] = mapped_column(Text, ForeignKey("conversations.id", ondelete="SET NULL"))
    cli_message_id: Mapped[str | None] = mapped_column(Text)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False, default="turn")
    model: Mapped[str | None] = mapped_column(Text)
    backend: Mapped[str] = mapped_column(Text, nullable=False)
    service_tier: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_creation_5m_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_creation_1h_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    web_search_requests: Mapped[int] = mapped_column(Integer, default=0)
    web_fetch_requests: Mapped[int] = mapped_column(Integer, default=0)
    raw: Mapped[dict | None] = mapped_column(JSONB)

    __table_args__ = (
        Index("idx_usage_events_conv_ts", "conversation_id", "timestamp"),
        Index("idx_usage_events_ts", "timestamp"),
        Index("idx_usage_events_kind_ts", "kind", "timestamp"),
    )


class ConversationMessageEmbedding(Base):
    __tablename__ = "conversation_message_embeddings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("messages.id", ondelete="CASCADE"),
        nullable=False,
    )
    conversation_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    content_length: Mapped[int] = mapped_column(Integer, nullable=False)
    message_timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    embedding_model: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(
        Vector(256),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint(
            "message_id",
            "embedding_model",
            name="uq_conversation_message_embeddings_message_model",
        ),
        Index("idx_conversation_message_embeddings_conversation_id", "conversation_id"),
        Index("idx_conversation_message_embeddings_user_id", "user_id"),
        Index("idx_conversation_message_embeddings_model", "embedding_model"),
    )


class SourceInventoryItem(Base):
    """Sommaire du contenu d'une source : ce qu'elle contient, pas les données elles-mêmes."""

    __tablename__ = "source_inventory_items"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    item_type: Mapped[str] = mapped_column(Text, nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str | None] = mapped_column(Text)
    parent_external_id: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    extra: Mapped[dict | None] = mapped_column(JSONB)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("source", "item_type", "external_id", name="uq_source_inventory_items_identity"),
        Index("idx_source_inventory_items_source_type", "source", "item_type"),
    )


class SourceInventoryRun(Base):
    """Dernier rafraîchissement par source — la date affichée doit être celle d'un succès, pas d'une tentative."""

    __tablename__ = "source_inventory_runs"

    source: Mapped[str] = mapped_column(Text, primary_key=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    item_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))


class AuditRun(Base):
    """A window of messages the conversation audit covered; the last closed daily run is the watermark."""

    __tablename__ = "audit_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    # Why: a window can be closed without being audited; its messages are behind the watermark but never read.
    audited: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    after_message_id: Mapped[int] = mapped_column(Integer, nullable=False)
    last_message_id: Mapped[int] = mapped_column(Integer, nullable=False)
    stats: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    summary: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # Why: each batch names its conversations and its state, so an interrupted run resumes the batches it lacks.
    batches: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    error: Mapped[str | None] = mapped_column(Text)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditIssue(Base):
    """A mechanism behind several findings: what an admin watches, accepts as one ticket, or ignores."""

    __tablename__ = "audit_issues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    # Why: the level above, where to act; many narrow issues read as a few themes.
    theme: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    action: Mapped[str] = mapped_column(Text, nullable=False)
    criteria: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    notion_page_id: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AuditSend(Base):
    """What an admin sent about the findings of one conversation: who was told, where, and in which words."""

    __tablename__ = "audit_sends"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    recipient_email: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    slack_channel: Mapped[str | None] = mapped_column(Text)
    slack_ts: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    sent_by: Mapped[str] = mapped_column(Text, nullable=False, info=EMAIL)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AuditFinding(Base):
    """One error the audit found on one message of a conversation."""

    __tablename__ = "audit_findings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("audit_runs.id", ondelete="CASCADE"), nullable=False)
    # Why: no foreign key, a finding outlives its conversation and is imported where the conversation is absent.
    conversation_id: Mapped[str] = mapped_column(Text, nullable=False)
    message_id: Mapped[int] = mapped_column(Integer, nullable=False)
    message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Why: who asked, as known when the finding was recorded; a conversation can change hands or be deleted later.
    author_email: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    criterion: Mapped[str] = mapped_column(Text, nullable=False)
    cause: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    verification: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    correction: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    origin: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    issue_id: Mapped[int | None] = mapped_column(ForeignKey("audit_issues.id", ondelete="SET NULL"))
    # Why: the admin who put the finding in its issue, or took it out; a run never undoes a grouping made by hand.
    grouped_by: Mapped[str | None] = mapped_column(Text, info=EMAIL)
    # Why: the message that told the author; a finding is told once, and shows in its conversation from then on.
    send_id: Mapped[int | None] = mapped_column(ForeignKey("audit_sends.id", ondelete="SET NULL"))
    # Why: readers of the conversation see what an admin approved, which may differ from the model's correction.
    told_correction: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("idx_audit_findings_run", "run_id"),
        Index("idx_audit_findings_message", "conversation_id", "message_id"),
        Index("idx_audit_findings_issue", "issue_id"),
        Index("idx_audit_findings_triage", "status", "severity"),
    )


class AuditObservation(Base):
    """Something an auditor saw that no criterion of the grid covers; the raw material of new criteria."""

    __tablename__ = "audit_observations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("audit_runs.id", ondelete="CASCADE"), nullable=False)
    conversation_id: Mapped[str] = mapped_column(Text, nullable=False)
    message_id: Mapped[int | None] = mapped_column(Integer)
    symptom: Mapped[str] = mapped_column(Text, nullable=False)
    mechanism: Mapped[str] = mapped_column(Text, nullable=False)
    why_serious: Mapped[str] = mapped_column(Text, nullable=False)
    detection: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (Index("idx_audit_observations_run", "run_id"),)


class AuditCriterion(Base):
    """One line of the audit grid: what counts as a finding, and how it is detected."""

    __tablename__ = "audit_criteria"

    code: Mapped[str] = mapped_column(Text, primary_key=True)
    family: Mapped[str] = mapped_column(Text, nullable=False)
    definition: Mapped[str] = mapped_column(Text, nullable=False)
    detection: Mapped[str] = mapped_column(Text, nullable=False)
    message_types: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    pattern: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    # Why: a finding on personal data tends to quote the data; its description is shown on the admin page only.
    personal_data: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # Why: only some findings say an answer is wrong; one on a secret or a slow query says nothing of its figures.
    about_content: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    added_at: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    added_by: Mapped[str] = mapped_column(Text, nullable=False, server_default="", info=EMAIL)


class Memory(Base):
    """Ce qu'une personne veut qu'Autometa sache d'elle, une phrase par ligne ; écrit ou accepté par elle seule."""

    __tablename__ = "memories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(Text, nullable=False, info=EMAIL)
    # Une clé de web.memories.SECTIONS.
    section: Mapped[str] = mapped_column(Text, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Why: le dernier jour où le souvenir vaut, à l'heure de Paris.
    expires_at: Mapped[date | None] = mapped_column(Date)

    __table_args__ = (Index("idx_memories_email", "email"),)


class MemoryProposal(Base):
    """Un changement de mémoire que l'agent propose dans une conversation : sa carte, que la personne garde ou ignore."""

    __tablename__ = "memory_proposals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        Text, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    # Why: unique — une réponse porte au plus une carte.
    turn_id: Mapped[int] = mapped_column(ForeignKey("turns.id", ondelete="CASCADE"), nullable=False, unique=True)
    proposed_to: Mapped[str] = mapped_column(Text, nullable=False, info=EMAIL)
    # add, replace, remove
    operation: Mapped[str] = mapped_column(Text, nullable=False)
    # Why: sans clé étrangère — le souvenir visé peut être supprimé avant la décision ; la carte le dit alors.
    memory_id: Mapped[int | None] = mapped_column(Integer)
    section: Mapped[str | None] = mapped_column(Text)
    text: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[date | None] = mapped_column(Date)
    # pending, kept, ignored, failed
    status: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("idx_memory_proposals_conversation", "conversation_id"),)
