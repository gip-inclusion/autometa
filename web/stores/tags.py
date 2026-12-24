"""Tag queries for conversations and reports."""

import re
from typing import Optional

from sqlalchemy import ColumnElement, Float, Text, and_, case, cast, distinct, func, literal_column, or_, select

from lib.taxonomy import expand_implications, invert_implications, load_implications
from web import access, config
from web.db import get_db
from web.helpers import utcnow
from web.models import Conversation as ConvModel
from web.models import ConversationMessageEmbedding as EmbeddingModel
from web.models import ConversationTag as ConvTagModel
from web.models import Message as MsgModel
from web.models import Report as ReportModel
from web.models import ReportTag as ReportTagModel
from web.models import Tag as TagModel
from web.stores.history import STATEMENT_TIMEOUT
from web.stores.records import Conversation, Report, Tag, conv_with_report_row, model_to_report, model_to_tag

# La configuration plein texte des échanges, écrite en constante comme dans l'index `idx_messages_fts`.
FRENCH = literal_column("'french'::regconfig")
# Sans réduction ni mots vides : relit les termes déjà réduits par la configuration française, et découpe le mot tel
# qu'il est tapé.
SIMPLE = literal_column("'simple'::regconfig")


def like_pattern(word: str) -> str:
    """Le motif ILIKE d'un mot, jokers `%` et `_` neutralisés."""
    return f"%{re.sub(r'([\\%_])', r'\\\1', word)}%"


def started(config: ColumnElement, word: str) -> ColumnElement:
    """Les termes du mot découpés selon `config`, chacun de 3 caractères ou plus valant pour son début."""
    # Why: la liste cherche pendant la frappe (« candi » trouve « candidatures »). Un terme plus court reste exact, sinon
    # « le » vaudrait pour tout ce qui commence par « le ».
    exact = cast(func.plainto_tsquery(config, word), Text)
    return func.to_tsquery(SIMPLE, func.regexp_replace(exact, r"'([^']{3,})'( |$)", r"'\1':*\2", "g"))


def like_patterns(query: str) -> list[str]:
    """Un motif ILIKE par mot de la requête, jokers `%` et `_` neutralisés."""
    return [like_pattern(word) for word in query.split()]


def matching_keys(session, link_model, key_column, tag_names: list[str]) -> set:
    """Clés portant tous les tags demandés, un terme générique valant pour ses termes précis."""
    # Why: filtrer sur `solutions-structurees` doit ramener ce qui est tagué `siae`, y compris via
    # une chaîne — d'où la fermeture transitive sur le graphe inversé des implications.
    reverse = invert_implications(load_implications(session))
    keys: set | None = None
    for name in tag_names:
        matched = set(
            session.scalars(
                select(key_column)
                .join(TagModel, TagModel.id == link_model.tag_id)
                .where(TagModel.name.in_(expand_implications([name], reverse)))
            )
        )
        keys = matched if keys is None else keys & matched
    return keys or set()


class TagsMixin:
    def get_all_tags(self, tag_type: Optional[str] = None) -> list[Tag]:
        with get_db() as session:
            stmt = select(TagModel)
            if tag_type:
                stmt = stmt.where(TagModel.type == tag_type).order_by(TagModel.label)
            else:
                stmt = stmt.order_by(TagModel.type, TagModel.label)
            models = session.scalars(stmt).all()
            return [model_to_tag(t) for t in models]

    def get_tags_by_type(self) -> dict[str, list[Tag]]:
        tags = self.get_all_tags()
        result: dict[str, list[Tag]] = {}
        for tag in tags:
            if tag.type not in result:
                result[tag.type] = []
            result[tag.type].append(tag)
        return result

    def get_used_conversation_tags_by_type(
        self,
        readable: ColumnElement[bool],
        active_tag_names: Optional[list[str]] = None,
        user_id: Optional[str] = None,
        origin: Optional[str] = None,
        member: Optional[str] = None,
    ) -> dict[str, list[Tag]]:
        """Tags used by the conversations `readable` lets through, grouped by type with counts."""
        with get_db() as session:
            conv_match = [or_(ConvModel.conv_type == "exploration", ConvModel.conv_type.is_(None))]

            if user_id:
                conv_match.append(ConvModel.user_id == user_id)
            if member:
                conv_match.append(access.member_is(member))
            if origin:
                conv_match.append(ConvModel.origin == origin)

            if active_tag_names:
                conv_match.append(
                    ConvModel.id.in_(
                        matching_keys(session, ConvTagModel, ConvTagModel.conversation_id, active_tag_names)
                    )
                )

            count_expr = func.count(distinct(case((and_(*conv_match), ConvModel.id))))
            stmt = (
                select(TagModel, count_expr)
                .join(ConvTagModel, TagModel.id == ConvTagModel.tag_id)
                .join(ConvModel, ConvTagModel.conversation_id == ConvModel.id)
                .where(or_(ConvModel.conv_type == "exploration", ConvModel.conv_type.is_(None)), readable)
                .group_by(TagModel.id, TagModel.name, TagModel.type, TagModel.label)
                .having(func.count(distinct(ConvModel.id)) > 0)
                .order_by(TagModel.type, TagModel.label)
            )

            result: dict[str, list[Tag]] = {}
            for t, count in session.execute(stmt).all():
                result.setdefault(t.type, []).append(model_to_tag(t, count))
            return result

    def get_used_report_tags_by_type(self) -> dict[str, list[Tag]]:
        """Get tags actually used by non-archived reports, grouped by type with counts."""
        with get_db() as session:
            stmt = (
                select(TagModel, func.count(distinct(ReportModel.id)))
                .join(ReportTagModel, TagModel.id == ReportTagModel.tag_id)
                .join(ReportModel, ReportTagModel.report_id == ReportModel.id)
                .where((ReportModel.archived == 0) | (ReportModel.archived.is_(None)))
                .group_by(TagModel.id)
                .order_by(TagModel.type, TagModel.label)
            )
            result: dict[str, list[Tag]] = {}
            for t, count in session.execute(stmt).all():
                result.setdefault(t.type, []).append(model_to_tag(t, count))
            return result

    def get_tag_by_name(self, name: str) -> Optional[Tag]:
        with get_db() as session:
            t = session.scalars(select(TagModel).where(TagModel.name == name)).first()
            if t:
                return model_to_tag(t)
            return None

    def set_conversation_tags(self, conv_id: str, tag_names: list[str], update_timestamp: bool = True) -> bool:
        with get_db() as session:
            existing = session.scalars(select(ConvTagModel).where(ConvTagModel.conversation_id == conv_id)).all()
            for ct in existing:
                session.delete(ct)

            for tag_name in tag_names:
                t = session.scalars(select(TagModel).where(TagModel.name == tag_name)).first()
                if t:
                    session.add(ConvTagModel(conversation_id=conv_id, tag_id=t.id))

            if update_timestamp:
                c = session.get(ConvModel, conv_id)
                if c:
                    c.updated_at = utcnow()
            return True

    def get_conversation_tags(self, conv_id: str) -> list[Tag]:
        with get_db() as session:
            stmt = (
                select(TagModel)
                .join(ConvTagModel, TagModel.id == ConvTagModel.tag_id)
                .where(ConvTagModel.conversation_id == conv_id)
                .order_by(TagModel.type, TagModel.label)
            )
            models = session.scalars(stmt).all()
            return [model_to_tag(t) for t in models]

    def get_conversation_tags_batch(self, conv_ids: list[str]) -> dict[str, list[Tag]]:
        if not conv_ids:
            return {}
        with get_db() as session:
            stmt = (
                select(ConvTagModel.conversation_id, TagModel)
                .join(TagModel, ConvTagModel.tag_id == TagModel.id)
                .where(ConvTagModel.conversation_id.in_(conv_ids))
                .order_by(TagModel.type, TagModel.label)
            )
            rows = session.execute(stmt).all()
            result: dict[str, list[Tag]] = {cid: [] for cid in conv_ids}
            for conv_id, t in rows:
                result[conv_id].append(model_to_tag(t))
            return result

    def set_report_tags(self, report_id: int, tag_names: list[str], update_timestamp: bool = True) -> bool:
        with get_db() as session:
            existing = session.scalars(select(ReportTagModel).where(ReportTagModel.report_id == report_id)).all()
            for rt in existing:
                session.delete(rt)

            for tag_name in tag_names:
                t = session.scalars(select(TagModel).where(TagModel.name == tag_name)).first()
                if t:
                    session.add(ReportTagModel(report_id=report_id, tag_id=t.id))

            if update_timestamp:
                r = session.get(ReportModel, report_id)
                if r:
                    r.updated_at = utcnow()
            return True

    def get_report_tags(self, report_id: int) -> list[Tag]:
        with get_db() as session:
            stmt = (
                select(TagModel)
                .join(ReportTagModel, TagModel.id == ReportTagModel.tag_id)
                .where(ReportTagModel.report_id == report_id)
                .order_by(TagModel.type, TagModel.label)
            )
            models = session.scalars(stmt).all()
            return [model_to_tag(t) for t in models]

    def get_report_tags_batch(self, report_ids: list[int]) -> dict[int, list[Tag]]:
        if not report_ids:
            return {}
        with get_db() as session:
            stmt = (
                select(ReportTagModel.report_id, TagModel)
                .join(TagModel, ReportTagModel.tag_id == TagModel.id)
                .where(ReportTagModel.report_id.in_(report_ids))
                .order_by(TagModel.type, TagModel.label)
            )
            rows = session.execute(stmt).all()
            result: dict[int, list[Tag]] = {rid: [] for rid in report_ids}
            for report_id, t in rows:
                result[report_id].append(model_to_tag(t))
            return result

    def list_conversations_with_tags(
        self,
        readable: ColumnElement[bool],
        user_id: Optional[str] = None,
        tag_names: Optional[list[str]] = None,
        limit: int = 100,
        authors: Optional[list[str]] = None,
        origin: Optional[str] = None,
        member: Optional[str] = None,
    ) -> list[tuple[Conversation, list[Tag]]]:
        with get_db() as session:
            stmt = select(ConvModel).where(
                or_(ConvModel.conv_type == "exploration", ConvModel.conv_type.is_(None)), readable
            )
            if origin:
                stmt = stmt.where(ConvModel.origin == origin)

            if user_id:
                stmt = stmt.where(ConvModel.user_id == user_id)
            if member:
                stmt = stmt.where(access.member_is(member))

            if authors:
                stmt = stmt.where(ConvModel.user_id.in_(authors))

            if tag_names:
                stmt = stmt.where(
                    ConvModel.id.in_(matching_keys(session, ConvTagModel, ConvTagModel.conversation_id, tag_names))
                )

            stmt = stmt.order_by(ConvModel.updated_at.desc()).limit(limit)
            convs = session.scalars(stmt).all()

            tags_by_conv = self._batch_fetch_conv_tags(session, [c.id for c in convs])

            # Why: the legacy SQL joined reports with `AND r.id IS NULL`, which never matches — kept as no report.
            return [(conv_with_report_row(c, None, None), tags_by_conv.get(c.id, [])) for c in convs]

    def search_conversation_ids_by_embedding(
        self,
        query_embedding: list[float],
        max_distance: float,
        exclude_id: str,
        limit: int,
        readable: ColumnElement[bool],
    ) -> list[str]:
        """Ids des conversations que `readable` laisse passer les plus proches du sens de la requête, les plus proches d'abord."""
        distance = func.min(
            EmbeddingModel.embedding.op("<=>", return_type=Float)(cast(query_embedding, EmbeddingModel.embedding.type))
        ).label("distance")
        stmt = (
            select(EmbeddingModel.conversation_id.label("cid"), distance)
            .join(ConvModel, ConvModel.id == EmbeddingModel.conversation_id)
            .where(
                EmbeddingModel.embedding_model == config.EMBEDDING_MODEL,
                EmbeddingModel.conversation_id != exclude_id,
                or_(ConvModel.conv_type == "exploration", ConvModel.conv_type.is_(None)),
                readable,
            )
            .group_by(EmbeddingModel.conversation_id)
            .order_by(distance)
            .limit(limit)
        )
        with get_db() as session:
            rows = session.execute(stmt).all()
        return [row.cid for row in rows if row.distance <= max_distance]

    def search_conversation_ids_by_keyword(
        self,
        query: str,
        readable: ColumnElement[bool],
        user_id: Optional[str] = None,
        limit: int = 100,
        member: Optional[str] = None,
    ) -> list[str]:
        """Ids des conversations que `readable` laisse passer dont le titre, l'auteur ou les échanges contiennent chacun des mots, au sens de la recherche plein texte française pour les échanges."""
        stmt = select(ConvModel.id).where(
            or_(ConvModel.conv_type == "exploration", ConvModel.conv_type.is_(None)), readable
        )
        # Why: le domaine commun des adresses ferait remonter toutes les conversations sur « gouv ».
        author = func.replace(ConvModel.user_id, "@inclusion.gouv.fr", "")
        # Why: l'expression doit être celle de l'index `idx_messages_fts`, constantes comprises, pour qu'il serve.
        # Postgres refuse un vecteur de plus de 1 Mo, d'où le début du message seulement. Un fil Slack est rangé en JSON,
        # où un retour à la ligne s'écrit `\n` et collerait son « n » au mot suivant ; ailleurs une barre oblique
        # inverse est du texte (LaTeX, chemins Windows) et reste telle quelle.
        start = func.left(MsgModel.content, literal_column("100000"))
        unescaped = func.regexp_replace(
            start, literal_column(r"'\\[nrt]'"), literal_column("' '"), literal_column("'g'")
        )
        vector = func.to_tsvector(
            FRENCH, case((MsgModel.type == literal_column("'slack_context'"), unescaped), else_=start)
        )
        searched = ("user", "assistant", "slack_context")
        words = query.split()
        with get_db() as session:
            # Why: plusieurs recherches lentes à la fois prenaient toutes les connexions du pool ; quel que soit l'index,
            # une recherche n'en garde jamais une plus longtemps. Passé le délai, Postgres annule la requête.
            session.execute(STATEMENT_TIMEOUT)
            counts = (
                session.execute(select(*(func.numnode(func.plainto_tsquery(FRENCH, w)) for w in words))).one()
                if words
                else ()
            )
            # Why: un mot vide (« le », « de ») ne donne aucun terme. Parmi d'autres mots, il est ignoré, comme le fait
            # Postgres ; seul, il est cherché comme avant le plein texte, en sous-chaîne, plutôt que de tout renvoyer.
            substring = not any(counts)
            for word, count in zip(words, counts):
                if count == 0 and not substring:
                    continue
                like = like_pattern(word)
                if substring:
                    found = MsgModel.content.ilike(like, escape="\\")
                else:
                    found = or_(vector.op("@@")(started(FRENCH, word)), vector.op("@@")(started(SIMPLE, word)))
                # Why: seuls les échanges et le fil Slack sont fouillés — les sorties d'outils pèsent l'essentiel de la
                # table, et l'index ne couvre que ces types.
                message_matches = ConvModel.id.in_(
                    select(MsgModel.conversation_id).where(MsgModel.type.in_(searched), found)
                )
                stmt = stmt.where(
                    or_(ConvModel.title.ilike(like, escape="\\"), author.ilike(like, escape="\\"), message_matches)
                )
            if user_id:
                stmt = stmt.where(ConvModel.user_id == user_id)
            if member:
                stmt = stmt.where(access.member_is(member))
            return list(session.scalars(stmt.order_by(ConvModel.updated_at.desc()).limit(limit)))

    def list_ranked_conversations_with_tags(
        self,
        order_ids: list[str],
        readable: ColumnElement[bool],
        user_id: Optional[str] = None,
        tag_names: Optional[list[str]] = None,
        authors: Optional[list[str]] = None,
        origin: Optional[str] = None,
        member: Optional[str] = None,
    ) -> list[tuple[Conversation, list[Tag]]]:
        """Conversations parmi `order_ids`, filtrées par tags et origine, rendues dans l'ordre donné, avec leurs tags."""
        if not order_ids:
            return []
        with get_db() as session:
            stmt = select(ConvModel).where(
                ConvModel.id.in_(order_ids),
                or_(ConvModel.conv_type == "exploration", ConvModel.conv_type.is_(None)),
                readable,
            )
            if user_id:
                stmt = stmt.where(ConvModel.user_id == user_id)
            if member:
                stmt = stmt.where(access.member_is(member))
            if origin:
                stmt = stmt.where(ConvModel.origin == origin)
            if authors:
                stmt = stmt.where(ConvModel.user_id.in_(authors))
            if tag_names:
                stmt = stmt.where(
                    ConvModel.id.in_(matching_keys(session, ConvTagModel, ConvTagModel.conversation_id, tag_names))
                )
            by_id = {c.id: c for c in session.scalars(stmt).all()}
            ordered = [by_id[cid] for cid in order_ids if cid in by_id]
            tags_by_conv = self._batch_fetch_conv_tags(session, [c.id for c in ordered])
            return [(conv_with_report_row(c, None, None), tags_by_conv.get(c.id, [])) for c in ordered]

    def list_reports_with_tags(
        self,
        tag_names: Optional[list[str]] = None,
        include_archived: bool = False,
        limit: int = 100,
        query: str = "",
        search_content: bool = False,
    ) -> list[tuple[Report, list[Tag]]]:
        searched = (ReportModel.title, ReportModel.content) if search_content else (ReportModel.title,)
        with get_db() as session:
            stmt = select(ReportModel).where(
                *(or_(*(column.ilike(like, escape="\\") for column in searched)) for like in like_patterns(query))
            )

            if not include_archived:
                stmt = stmt.where(or_(ReportModel.archived == 0, ReportModel.archived.is_(None)))

            if tag_names:
                stmt = stmt.where(
                    ReportModel.id.in_(matching_keys(session, ReportTagModel, ReportTagModel.report_id, tag_names))
                )

            stmt = stmt.order_by(ReportModel.updated_at.desc()).limit(limit)
            reports = session.scalars(stmt).all()

            tags_by_report = self._batch_fetch_report_tags(session, [r.id for r in reports])

            return [(model_to_report(r), tags_by_report.get(r.id, [])) for r in reports]

    @staticmethod
    def _batch_fetch_conv_tags(session, conv_ids: list[str]) -> dict[str, list[Tag]]:
        result: dict[str, list[Tag]] = {cid: [] for cid in conv_ids}
        if not conv_ids:
            return result
        stmt = (
            select(ConvTagModel.conversation_id, TagModel)
            .join(TagModel, ConvTagModel.tag_id == TagModel.id)
            .where(ConvTagModel.conversation_id.in_(conv_ids))
            .order_by(TagModel.type, TagModel.label)
        )
        rows = session.execute(stmt).all()
        for conv_id, t in rows:
            result[conv_id].append(model_to_tag(t))
        return result

    @staticmethod
    def _batch_fetch_report_tags(session, report_ids: list[int]) -> dict[int, list[Tag]]:
        result: dict[int, list[Tag]] = {rid: [] for rid in report_ids}
        if not report_ids:
            return result
        stmt = (
            select(ReportTagModel.report_id, TagModel)
            .join(TagModel, ReportTagModel.tag_id == TagModel.id)
            .where(ReportTagModel.report_id.in_(report_ids))
            .order_by(TagModel.type, TagModel.label)
        )
        rows = session.execute(stmt).all()
        for report_id, t in rows:
            result[report_id].append(model_to_tag(t))
        return result
