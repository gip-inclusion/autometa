"""Façade des tableaux de bord — seul module de ce dépôt qu'un TDB a le droit d'importer."""

# Les tableaux de bord vivent sur S3, hors du dépôt : aucun diff ne les voit, donc aucun refactor
# ne peut mesurer ce qu'il casse chez eux. Plutôt que de courir après les cassures, on réduit la
# surface où elles peuvent se produire — cette façade est un contrat, ses tests en sont la preuve.

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from lib import query, variants
from lib.datadog import by_count
from lib.facade_imports import APPLICATION_PACKAGES, FACADE, facade_violations
from lib.query import CallerType, QueryResult
from web import config
from web.db import get_db
from web.models import Dashboard, DashboardPublication

__all__ = [
    "APPLICATION_PACKAGES",
    "FACADE",
    "VERSION",
    "QueryResult",
    "by_count",
    "count_datadog",
    "count_zendesk_views",
    "facade_violations",
    "list_dashboards",
    "list_variants",
    "query_airtable",
    "query_appli_monrecap",
    "query_attio",
    "query_autometa_tables",
    "query_brevo",
    "query_data_inclusion",
    "query_datadog",
    "query_github",
    "query_matomo",
    "query_metabase",
    "query_notion",
    "query_storage",
    "query_tally",
    "read_github_file",
    "sample_datadog",
    "search_github_code",
    "search_zendesk_tickets",
    "zendesk_view_ticket_dates",
]

VERSION = 1


def list_variants(slug: str | None = None) -> list[dict]:
    """Déclinaisons déclarées du tableau de bord dont le cron tourne : clé, libellé, jeton, chemin."""
    slug = slug or config.dashboard_slug()
    if slug is None:
        raise RuntimeError("AUTOMETA_DASHBOARD_SLUG absent : le cron ne sait pas pour quel tableau de bord il tourne")
    return variants.list_variants(slug)


def query_matomo(instance: str, method: str, params: dict | None = None, timeout: int = 180) -> QueryResult:
    """Interroge l'API Matomo. Renvoie un QueryResult, ne lève jamais."""
    return query.execute_matomo_query(
        instance=instance, caller=CallerType.APP, method=method, params=params, timeout=timeout
    )


def query_metabase(instance: str, sql: str | None = None, card_id: int | None = None, timeout: int = 60) -> QueryResult:
    """Interroge Metabase, par SQL ou par carte. Renvoie un QueryResult, ne lève jamais."""
    return query.execute_metabase_query(
        instance=instance, caller=CallerType.APP, sql=sql, card_id=card_id, timeout=timeout
    )


def query_data_inclusion(sql: str, timeout: int = 60) -> QueryResult:
    """Interroge le datawarehouse data·inclusion. Renvoie un QueryResult, ne lève jamais."""
    return query.execute_data_inclusion_query(sql=sql, caller=CallerType.APP, timeout=timeout)


def query_datadog(
    search: str,
    days: int = 7,
    group_by: list[str | dict] | None = None,
    compute: list[dict] | None = None,
    window: tuple[str, str] | None = None,
    timeout: int = 60,
) -> QueryResult:
    """Agrège les logs Datadog sur `window` ou les `days` derniers jours. Renvoie un QueryResult, ne lève jamais."""
    return query.execute_datadog_query(
        search=search,
        caller=CallerType.APP,
        days=days,
        group_by=group_by,
        compute=compute,
        window=window,
        timeout=timeout,
    )


def count_datadog(
    search: str,
    days: int = 7,
    distinct: str | None = None,
    window: tuple[str, str] | None = None,
    timeout: int = 60,
) -> QueryResult:
    """Compte les événements Datadog, et la cardinalité de `distinct` s'il est donné. Ne lève jamais."""
    return query.execute_datadog_count(
        search=search, caller=CallerType.APP, days=days, distinct=distinct, window=window, timeout=timeout
    )


def sample_datadog(
    service: str,
    search: str = "",
    days: int = 7,
    limit: int = 100,
    window: tuple[str, str] | None = None,
    timeout: int = 60,
) -> QueryResult:
    """Renvoie jusqu'à `limit` événements bruts du service `service`, du plus récent au plus ancien. Ne lève jamais."""
    return query.execute_datadog_events(
        service=service, caller=CallerType.APP, search=search, days=days, limit=limit, window=window, timeout=timeout
    )


def query_autometa_tables(sql: str, timeout: int = 60) -> QueryResult:
    """Interroge autometa_tables_db. Renvoie un QueryResult, ne lève jamais."""
    return query.execute_autometa_tables_query(sql=sql, caller=CallerType.APP, timeout=timeout)


def query_airtable(
    base_id: str,
    table: str,
    view: str | None = None,
    fields: list[str] | None = None,
    formula: str | None = None,
    timeout: int = 60,
) -> QueryResult:
    """Lit les enregistrements d'une table ou d'une vue Airtable. Renvoie un QueryResult, ne lève jamais."""
    return query.execute_airtable_query(
        base_id=base_id, table=table, caller=CallerType.APP, view=view, fields=fields, formula=formula, timeout=timeout
    )


def query_storage(sql: str, params: dict | None = None, timeout: int = 60) -> QueryResult:
    """Lit et écrit dans le schéma dashboard_storage. Renvoie un QueryResult, ne lève jamais."""
    return query.execute_dashboard_storage_query(sql=sql, caller=CallerType.APP, params=params, timeout=timeout)


def query_appli_monrecap(sql: str, params: dict | None = None, timeout: int = 60) -> QueryResult:
    """Lit et écrit dans la base applicative Mon Récap. Renvoie un QueryResult, ne lève jamais."""
    return query.execute_appli_monrecap_query(sql=sql, caller=CallerType.APP, params=params, timeout=timeout)


def query_github(path: str, params: dict | None = None, timeout: int = 30) -> QueryResult:
    """Lit l'API REST GitHub (GET seulement) d'un dépôt public permis, `path` en `repos/<org>/<dépôt>/…`. Ne lève jamais."""
    return query.execute_github_query(path=path, caller=CallerType.APP, params=params, timeout=timeout)


def read_github_file(repo: str, path: str, ref: str | None = None) -> QueryResult:
    """Contenu texte d'un fichier d'un dépôt public permis (`repo` en `org/dépôt`). Ne lève jamais."""
    return query.execute_github_file(repo=repo, path=path, caller=CallerType.APP, ref=ref)


def search_github_code(
    repo: str,
    pattern: str,
    ref: str | None = None,
    glob: str | None = None,
    ignore_case: bool = False,
    max_results: int = 200,
) -> QueryResult:
    """Cherche une expression régulière étendue dans un dépôt public permis : `{commit, total, matches}`. Ne lève jamais."""
    return query.execute_github_search(
        repo=repo,
        pattern=pattern,
        caller=CallerType.APP,
        ref=ref,
        glob=glob,
        ignore_case=ignore_case,
        max_results=max_results,
    )


def query_notion(database_id: str, filter: dict | None = None, sorts: list[dict] | None = None) -> QueryResult:
    """Lit toutes les pages d'une base Notion, filtrées et triées selon l'API Notion. Ne lève jamais."""
    return query.execute_notion_query(database_id=database_id, caller=CallerType.APP, filter=filter, sorts=sorts)


def query_brevo(instance: str, method: str, params: dict | None = None, timeout: int = 60) -> QueryResult:
    """Lit un compte Brevo : `templates`, `campaigns` ou `sends_by_template`. Sans contacts. Ne lève jamais."""
    return query.execute_brevo_query(
        instance=instance, method=method, caller=CallerType.APP, params=params, timeout=timeout
    )


def query_attio(method: str, params: dict | None = None, timeout: int = 60) -> QueryResult:
    """Lit le CRM Attio : `objects`, `attributes`, `options`, `records`, `count`, `lists` ou `entries`.

    Sans emails ni téléphones. Ne lève jamais.
    """
    return query.execute_attio_query(method=method, caller=CallerType.APP, params=params, timeout=timeout)


def query_tally(form_id: str, filter: str | None = None, timeout: int = 30) -> QueryResult:
    """Lit les questions et les réponses d'un formulaire Tally : {questions, submissions}. Ne lève jamais."""
    return query.execute_tally_query(form_id=form_id, caller=CallerType.APP, filter=filter, timeout=timeout)


def search_zendesk_tickets(
    search: str, sort_by: str | None = None, sort_order: str | None = None, max_results: int = 100
) -> QueryResult:
    """Cherche des tickets Zendesk (syntaxe de recherche Zendesk), sujets caviardés. Ne lève jamais."""
    return query.execute_zendesk_search(
        query=search, caller=CallerType.APP, sort_by=sort_by, sort_order=sort_order, max_results=max_results
    )


def count_zendesk_views(view_ids: list[int]) -> QueryResult:
    """Nombre de tickets de chaque vue Zendesk : {view_id: nombre}. Ne lève jamais."""
    return query.execute_zendesk_view_counts(view_ids=view_ids, caller=CallerType.APP)


def zendesk_view_ticket_dates(view_id: int) -> QueryResult:
    """Dates de création (`created_at`) des tickets d'une vue Zendesk, sans autre champ. Ne lève jamais."""
    return query.execute_zendesk_view_dates(view_id=view_id, caller=CallerType.APP)


def list_dashboards() -> QueryResult:
    """Catalogue des tableaux de bord actifs et de leurs publications en ligne, sans auteur. Ne lève jamais."""
    try:
        with get_db() as session:
            dashboards = session.scalars(select(Dashboard).where(~Dashboard.is_archived).order_by(Dashboard.slug))
            publications = session.execute(
                select(
                    DashboardPublication.dashboard_slug,
                    DashboardPublication.environment,
                    DashboardPublication.published_at,
                )
                .where(DashboardPublication.unpublished_at.is_(None))
                .order_by(DashboardPublication.published_at)
            ).all()
            catalog = [
                {
                    "slug": d.slug,
                    "title": d.title,
                    "description": d.description,
                    "website": d.website,
                    "category": d.category,
                    "has_cron": d.has_cron,
                    "has_api_access": d.has_api_access,
                    "created_at": d.created_at.isoformat(),
                    "updated_at": d.updated_at.isoformat(),
                    "publications": [
                        {"environment": environment, "published_at": published_at.isoformat()}
                        for slug, environment, published_at in publications
                        if slug == d.slug
                    ],
                }
                for d in dashboards
            ]
    except SQLAlchemyError as e:
        return QueryResult(success=False, data=None, error=str(e))
    return QueryResult(success=True, data=catalog)
