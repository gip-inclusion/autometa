"""The audit's night: the nightly run, then on Mondays the weekly pass."""

import argparse
import logging
from contextlib import contextmanager

from web import alerts, audit_run, audit_weekly, config
from web.audit_run import Policy
from web.helpers import utcnow

logger = logging.getLogger(__name__)


def tonight() -> None:
    """The night's audit, run by the cron task where conversations are audited at all."""
    if config.ENV.audits_conversations:
        night(Policy())


@contextmanager
def alerted(what: str):
    """Says in the alert channel that `what` failed, with the class of the error alone, and lets the error go on."""
    try:
        yield
    except Exception as error:
        # Why: nobody reads the task's logs; the class alone, since the text may quote a conversation.
        alerts.notify_alert_channel(
            f":x: Audit des conversations : {what} a échoué ({type(error).__name__}), voir les journaux de la tâche."
        )
        raise


def night(
    policy: Policy, after: int | None = None, last: int | None = None, weekly: bool = False, only_weekly: bool = False
) -> None:
    """The nightly run, then the weekly pass on Mondays or when asked."""
    try:
        if not only_weekly:
            with alerted("la nuit"):
                run = audit_run.nightly(policy, after, last)
            logger.info("audit: %s", f"run {run.id} {run.status}, {run.stats}" if run else "no nightly run")
    finally:
        # Why: the weekly pass reads the findings already recorded; a failed night does not cost the week its pass.
        if weekly or only_weekly or utcnow().weekday() == 0:
            with alerted("la passe hebdomadaire"):
                run = audit_weekly.weekly(policy)
            logger.info("audit: %s", f"weekly run {run.id}, {run.stats}" if run else "no weekly run")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("database", "metabase"), default="database")
    parser.add_argument("--after", type=int, help="le message après lequel commencer, quand aucun run n'existe")
    parser.add_argument("--last", type=int, help="le dernier message de la fenêtre")
    parser.add_argument("--unaudited", action="store_true", help="clore la fenêtre sans l'auditer")
    parser.add_argument("--weekly", action="store_true", help="faire la passe hebdomadaire quel que soit le jour")
    parser.add_argument("--only-weekly", action="store_true", help="la passe hebdomadaire seule, sans run nocturne")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    policy = Policy(source=args.source)
    if args.unaudited:
        run = audit_run.open_run(audit_run.reader(policy), policy, args.after, args.last, audited=False)
        logger.info("audit: %s", f"run {run.id} closed unaudited" if run else "no run")
        return
    night(policy, args.after, args.last, weekly=args.weekly, only_weekly=args.only_weekly)


if __name__ == "__main__":
    main()
