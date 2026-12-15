"""Deployment environment and the capabilities each value grants."""

from enum import StrEnum


class Environment(StrEnum):
    DEV = "dev"
    REVIEW = "review"
    STAGING = "staging"
    PROD = "prod"

    @classmethod
    def current(cls, raw: str | None) -> "Environment":
        """Resolve the configured value; unset/empty is local dev, anything unknown fails loud."""
        if not raw:
            return cls.DEV
        return cls(raw)

    @property
    def is_server(self) -> bool:
        """True on any deployed instance: write-guard active, agents run unsandboxed."""
        return self is not Environment.DEV

    @property
    def seeds_fixtures(self) -> bool:
        """True only on review apps, whose empty database gets a demo set of conversations and dashboards."""
        return self is Environment.REVIEW

    @property
    def shows_staging_banner(self) -> bool:
        """True on non-prod deployed instances, where users must be sent back to prod."""
        return self in (Environment.STAGING, Environment.REVIEW)

    @property
    def owns_bucket(self) -> bool:
        """True only for prod: staging's bucket also holds the review apps' files, which its database does not know."""
        return self is Environment.PROD

    @property
    def owns_shared_db(self) -> bool:
        """True only for prod, the single instance that maintains the shared autometa_tables_db."""
        return self is Environment.PROD

    @property
    def audits_conversations(self) -> bool:
        """True only for prod: the nightly audit reads real conversations and spends the shared model quota."""
        return self is Environment.PROD

    @property
    def posts_alerts(self) -> bool:
        """True only for prod: the shared Slack alert channel must not carry staging or review noise."""
        return self is Environment.PROD

    @property
    def messages_people(self) -> bool:
        """True only for prod: nobody gets a Slack message about a conversation of a staging, review or local instance."""
        return self is Environment.PROD

    @property
    def answers_public_dashboard_links(self) -> bool:
        """True only for prod: one Slack app serves every instance, and a single one must answer for the public site."""
        return self is Environment.PROD
