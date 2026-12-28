"""Dashboard read access."""

from collections.abc import Collection
from typing import NamedTuple

from sqlalchemy import func, select

from web.db import get_db
from web.models import Dashboard as DashboardModel
from web.models import DashboardTag as DashboardTagModel
from web.models import Tag as TagModel
from web.models import User as UserModel
from web.stores.tags import matching_keys


class NamedDashboard(NamedTuple):
    """Ce qui désigne un tableau de bord à qui le voit cité ; `owner` est un nom, à défaut une adresse."""

    slug: str
    title: str
    owner_email: str
    owner: str
    archived: bool
    persists: bool

    def is_owned_by(self, email: str | None) -> bool:
        return self.owner_email.lower() == (email or "").lower()


def dashboard_to_dict(d, tags: list[str]) -> dict:
    return {
        "slug": d.slug,
        "title": d.title,
        "description": d.description or "",
        "website": d.website,
        "category": d.category,
        "tags": tags,
        "authors": [d.first_author_email],
        "first_author_email": d.first_author_email,
        "conversation_id": d.created_in_conversation_id,
        "created_at": d.created_at,
        "updated": d.updated_at,
        "is_archived": d.is_archived,
        "has_api_access": d.has_api_access,
        "has_cron": d.has_cron,
        "has_persistence": d.has_persistence,
        "cron_schedule": d.cron_schedule,
        "cron_timeout": d.cron_timeout,
        "cron_enabled": d.cron_enabled,
        "obfuscate_variants": d.obfuscate_variants,
        "url": f"/interactive/{d.slug}/",
        "is_interactive": True,
    }


def serialize_dashboards(session, dashboards: list) -> list[dict]:
    if not dashboards:
        return []
    slugs = [d.slug for d in dashboards]
    tag_rows = session.execute(
        select(DashboardTagModel.dashboard_slug, TagModel.name)
        .join(TagModel, TagModel.id == DashboardTagModel.tag_id)
        .where(DashboardTagModel.dashboard_slug.in_(slugs))
    ).all()
    tags_by_slug: dict[str, list[str]] = {}
    for slug, name in tag_rows:
        tags_by_slug.setdefault(slug, []).append(name)
    return [dashboard_to_dict(d, tags_by_slug.get(d.slug, [])) for d in dashboards]


def matching_slugs(session, tag_names: list[str]) -> set[str]:
    """Slugs portant tous les tags demandés, implications comprises."""
    return matching_keys(session, DashboardTagModel, DashboardTagModel.dashboard_slug, tag_names)


class DashboardsMixin:
    def list_dashboards(self, include_archived: bool = False, tag_names: list[str] | None = None) -> list[dict]:
        """Dashboards from the DB, sorted by `updated_at` desc. Active only unless include_archived."""
        with get_db() as session:
            stmt = select(DashboardModel).order_by(DashboardModel.updated_at.desc())
            if not include_archived:
                stmt = stmt.where(~DashboardModel.is_archived)
            if tag_names:
                stmt = stmt.where(DashboardModel.slug.in_(matching_slugs(session, tag_names)))
            return serialize_dashboards(session, list(session.scalars(stmt).all()))

    def get_used_dashboard_tags_by_type(
        self, include_archived: bool = False, slugs: set[str] | None = None
    ) -> dict[str, list[dict]]:
        """Tags réellement portés par des TDB (ou par ceux de `slugs`), groupés par facette, avec compteurs."""
        with get_db() as session:
            stmt = (
                select(TagModel, func.count(DashboardModel.slug))
                .join(DashboardTagModel, DashboardTagModel.tag_id == TagModel.id)
                .join(DashboardModel, DashboardModel.slug == DashboardTagModel.dashboard_slug)
                .where(TagModel.active)
                .group_by(TagModel.id)
                .order_by(TagModel.label)
            )
            if not include_archived:
                stmt = stmt.where(~DashboardModel.is_archived)
            if slugs is not None:
                stmt = stmt.where(DashboardModel.slug.in_(slugs))

            by_facet: dict[str, list[dict]] = {}
            for tag, count in session.execute(stmt).all():
                by_facet.setdefault(tag.type, []).append({"name": tag.name, "label": tag.label, "count": count})
            return by_facet

    def list_archived_dashboards(self, tag_names: list[str] | None = None) -> list[dict]:
        """Archived dashboards only, sorted by `updated_at` desc."""
        with get_db() as session:
            stmt = select(DashboardModel).where(DashboardModel.is_archived).order_by(DashboardModel.updated_at.desc())
            if tag_names:
                stmt = stmt.where(DashboardModel.slug.in_(matching_slugs(session, tag_names)))
            return serialize_dashboards(session, list(session.scalars(stmt).all()))

    def get_dashboard(self, slug: str) -> dict | None:
        """Single dashboard (any archived status) as a dict, or None."""
        with get_db() as session:
            d = session.scalar(select(DashboardModel).where(DashboardModel.slug == slug))
            if d is None:
                return None
            return serialize_dashboards(session, [d])[0]

    def name_dashboards(self, slugs: Collection[str]) -> dict[str, NamedDashboard]:
        """Les tableaux de bord déclarés parmi ces slugs, archivés compris, lus en une requête."""
        if not slugs:
            return {}
        with get_db() as session:
            stmt = (
                select(
                    DashboardModel.slug,
                    DashboardModel.title,
                    DashboardModel.first_author_email,
                    func.coalesce(func.nullif(UserModel.name, ""), DashboardModel.first_author_email),
                    DashboardModel.is_archived,
                    DashboardModel.has_persistence,
                )
                .outerjoin(UserModel, UserModel.email == func.lower(DashboardModel.first_author_email))
                .where(DashboardModel.slug.in_(slugs))
            )
            return {row[0]: NamedDashboard(*row) for row in session.execute(stmt)}
