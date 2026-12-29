"""Recherche de passages et relecture dans les messages des conversations."""

import re
from datetime import datetime

from sqlalchemy import ColumnElement, and_, false, func, or_, select, text

from web import access
from web.db import get_db
from web.models import Conversation as ConvModel
from web.models import Message as MsgModel

# Why: sans index plein texte sur `messages`, les vecteurs se calculent à la demande, sur les seuls messages d'une
# personne. Le classement est BM25 (k1 = 1,2 ; b = 0,75) sur ses messages ; l'âge retire ensuite jusqu'à la moitié du
# score, par demi-vie de 30 jours, pour qu'une règle remplacée ne passe pas devant celle qui la remplace. La taille
# d'un message y est son nombre de lexèmes distincts (`length(tsvector)`), pas son nombre de mots. Un appel d'outil
# est écrit en JSON, retours à la ligne et accents échappés (`\n`, `\u00e9`) : on cherche dans ses valeurs décodées,
# sauf son identifiant ; un appel que Postgres ne lit pas comme un objet JSON se cherche tel quel. Postgres refuse un
# vecteur de plus de 1 Mo : d'un message plus long (un CSV collé, un fichier écrit), seul le début est cherché, et
# 100 000 caractères restent loin de cette limite.
RANKED_PASSAGES = text("""
    with docs as materialized (
        select m.id, m.conversation_id, c.title, m.type, m.timestamp, to_tsvector('french', left(
            case when m.type = 'tool_use' and left(m.content, 1) = '{' and pg_input_is_valid(m.content, 'jsonb') then (
                select string_agg(value #>> '{}', ' ')
                from jsonb_path_query(m.content::jsonb - 'id', 'strict $.** ? (@.type() == "string")') value)
            else m.content end, 100000)) as tsv
        from messages m join conversations c on c.id = m.conversation_id
        where c.user_id = :user_id and (c.conv_type = 'exploration' or c.conv_type is null)
          and c.id is distinct from :exclude_id and m.type = any(:types) and (:private or c.access <> 'restricted')
    ),
    terms as (
        select distinct lexeme
        from unnest(:words) w, unnest(tsvector_to_array(to_tsvector('french', w))) lexeme
    ),
    hits as (
        select d.id, entry.lexeme, cardinality(entry.positions) as tf, length(d.tsv) as size
        from docs d, unnest(d.tsv) entry
        where d.tsv @@ (select to_tsquery('simple', string_agg(quote_literal(lexeme), ' | ')) from terms)
          and entry.lexeme in (select lexeme from terms)
    ),
    weights as (
        select lexeme, ln(1 + ((select count(*) from docs) - count(*) + 0.5) / (count(*) + 0.5)) as weight
        from hits group by lexeme
    )
    select d.id, d.conversation_id, d.title, d.type, d.timestamp,
           sum(weight * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * size / (select avg(length(tsv)) from docs))))
           * (0.5 + 0.5 * power(0.5, extract(epoch from now() - d.timestamp) / 86400 / 30)) as score
    from hits join weights using (lexeme) join docs d using (id)
    group by d.id, d.conversation_id, d.title, d.type, d.timestamp
    order by score desc, d.id desc
    limit :limit
""")

# Why: un appel écrit avec son identifiant va avec la sortie qui le cite. Avant, rien ne les liait, et les sorties
# d'appels lancés ensemble arrivent dans l'ordre où ils finissent : seul un appel suivi aussitôt d'une sortie, sans
# autre appel juste avant lui ni autre sortie juste après, en a une qui est sûrement la sienne. L'extrait se prend dans
# le texte où RANKED_PASSAGES a cherché.
PASSAGE_DETAILS = text(r"""
    select m.id,
           (select count(*) from messages p where p.conversation_id = m.conversation_id and p.id <= m.id) as position,
           ts_headline('french', left(
                       case when m.type = 'tool_use' and left(m.content, 1) = '{'
                                 and pg_input_is_valid(m.content, 'jsonb') then (
                           select string_agg(value #>> '{}', ' ')
                           from jsonb_path_query(m.content::jsonb - 'id', 'strict $.** ? (@.type() == "string")') value)
                       else m.content end, 100000),
                       to_tsquery('french', :query),
                       'StartSel=«, StopSel=», MaxWords=48, MinWords=24') as snippet,
           case
               when call.id is not null then (
                   select left(r.content, 600) from messages r
                   where r.conversation_id = m.conversation_id and r.id > m.id and r.type = 'tool_result'
                     and position('"tool_use_id": "' || call.id || '"' in left(r.content, 200)) > 0
                   order by r.id limit 1)
               when before.type is distinct from 'tool_use' and after.type = 'tool_result'
                    and later.type is distinct from 'tool_result' then left(after.content, 600)
           end as output
    from messages m
    cross join lateral (select substring(m.content from '^\{"tool": "[^"]*", "id": "([^"]+)"') as id) call
    left join lateral (
        select p.type from messages p where p.conversation_id = m.conversation_id and p.id < m.id
        order by p.id desc limit 1) before on true
    left join lateral (
        select n.type, n.content from messages n where n.conversation_id = m.conversation_id and n.id > m.id
        order by n.id limit 1) after on true
    left join lateral (
        select n.type from messages n where n.conversation_id = m.conversation_id and n.id > m.id
        order by n.id limit 1 offset 1) later on true
    where m.id = any(:ids)
""")

STATEMENT_TIMEOUT = text("set local statement_timeout = '5s'")

# Une commande du CLI, comme /compact, à la différence d'une adresse comme /c/<id> ; la même expression sert à Postgres.
COMMAND = re.compile(r"/[\w:-]+(\s|$)")


def tellable(session, user_id: str, conv_id: str) -> ColumnElement[bool]:
    """Les autres conversations de la personne dont le titre peut être dit à l'agent dans celle-ci."""
    conv = session.get(ConvModel, conv_id)
    # Why: aucune pour une conversation venue de Slack ; ses réponses partent dans un fil, parfois d'un canal
    # public, où les titres des conversations de la personne n'ont pas à être cités.
    if conv is None or conv.origin == "slack":
        return false()
    exploration = or_(ConvModel.conv_type == "exploration", ConvModel.conv_type.is_(None))
    others = and_(ConvModel.user_id == user_id, exploration, ConvModel.id != conv_id)
    # Why: la liste entre dans ce que lit l'agent ici ; les titres des conversations privées de la personne n'y entrent
    # que si elle est seule à lire cette conversation.
    return others if access.alone(conv, user_id) else and_(others, ConvModel.access != access.RESTRICTED)


class HistoryMixin:
    def search_passages(
        self,
        words: list[str],
        user_id: str,
        types: tuple[str, ...],
        exclude_id: str | None = None,
        private: bool = False,
        limit: int = 400,
    ) -> list:
        """Messages de la personne contenant un des mots, les mieux classés d'abord ; ses privées avec `private`."""
        with get_db() as session:
            session.execute(STATEMENT_TIMEOUT)
            return session.execute(
                RANKED_PASSAGES,
                {
                    "words": words,
                    "user_id": user_id,
                    "types": list(types),
                    "exclude_id": exclude_id,
                    "private": private,
                    "limit": limit,
                },
            ).all()

    def passage_details(self, message_ids: list[int], words: list[str]) -> dict:
        """Par message : sa position dans la conversation, un extrait autour des mots, le début de la sortie d'un appel."""
        with get_db() as session:
            session.execute(STATEMENT_TIMEOUT)
            rows = session.execute(PASSAGE_DETAILS, {"ids": message_ids, "query": " | ".join(words)}).all()
        return {row.id: row for row in rows}

    def read_messages(self, conv_id: str, types: tuple[str, ...], first: int = 1, last: int | None = None) -> list:
        """Messages de ces types entre deux positions, la position comptant tous les messages de la conversation."""
        numbered = (
            select(
                MsgModel.id,
                MsgModel.type,
                MsgModel.timestamp,
                MsgModel.content,
                func.row_number().over(order_by=MsgModel.id).label("position"),
            )
            .where(MsgModel.conversation_id == conv_id)
            .subquery()
        )
        stmt = select(numbered).where(numbered.c.position >= first, numbered.c.type.in_(types))
        if last is not None:
            stmt = stmt.where(numbered.c.position <= last)
        with get_db() as session:
            return session.execute(stmt.order_by(numbered.c.position)).all()

    def list_titles_before(self, user_id: str, conv_id: str, limit: int) -> list:
        """Dernières conversations de la personne ouvertes avant celle-ci : date, identifiant, titre."""
        opened = select(ConvModel.created_at).where(ConvModel.id == conv_id).scalar_subquery()
        with get_db() as session:
            return session.execute(
                select(ConvModel.created_at, ConvModel.id, ConvModel.title)
                .where(tellable(session, user_id, conv_id), ConvModel.created_at < opened)
                .order_by(ConvModel.created_at.desc())
                .limit(limit)
            ).all()

    def list_titles_since(self, user_id: str, conv_id: str, since: datetime, limit: int) -> list:
        """Les autres conversations de la personne ouvertes ou reprises depuis `since` : date, identifiant, titre, et leur nombre."""
        at = func.greatest(ConvModel.created_at, func.max(MsgModel.timestamp)).label("at")
        with get_db() as session:
            return session.execute(
                select(at, ConvModel.id, ConvModel.title, func.count().over().label("total"))
                .join(MsgModel, and_(MsgModel.conversation_id == ConvModel.id, MsgModel.type == "user"))
                # Why: toute question avance `updated_at` ; ce filtre évite de relire les messages de tout l'historique.
                .where(tellable(session, user_id, conv_id), ConvModel.updated_at > since)
                .group_by(ConvModel.id)
                .having(at.element > since)
                .order_by(at.desc())
                .limit(limit)
            ).all()

    def last_told_at(self, conv_id: str, seen_through: int) -> datetime | None:
        """Quand est partie la dernière question qu'un moteur a vue avec ce qui avait changé avant elle."""
        with get_db() as session:
            return session.scalar(
                select(MsgModel.timestamp)
                .where(
                    MsgModel.conversation_id == conv_id,
                    MsgModel.id <= seen_through,
                    MsgModel.type == "user",
                    # Why: une commande part sans la note des changements ; ils restent à dire au tour suivant.
                    ~MsgModel.content.regexp_match(f"^{COMMAND.pattern}"),
                )
                .order_by(MsgModel.id.desc())
                .limit(1)
            )

    def question_authors(self, conv_id: str, since: datetime) -> set[str]:
        """Qui a écrit les questions posées depuis `since`, comprise ; sans auteur connu, la propriétaire."""
        author = func.lower(func.coalesce(MsgModel.author_email, ConvModel.user_id, ""))
        with get_db() as session:
            return set(
                session.scalars(
                    select(author)
                    .join(ConvModel, ConvModel.id == MsgModel.conversation_id)
                    .where(MsgModel.conversation_id == conv_id, MsgModel.type == "user", MsgModel.timestamp >= since)
                )
            )
