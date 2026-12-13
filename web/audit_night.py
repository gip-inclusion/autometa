"""The audit's night in its own container: the nightly run, then on Mondays the weekly pass."""

import argparse
import logging
from contextlib import contextmanager

from web import alerts, audit_run, audit_weekly, config, scalingo
from web.audit_run import Policy
from web.helpers import utcnow

logger = logging.getLogger(__name__)


def launch() -> None:
    """Starts the night's audit in a container of its own, where conversations are audited at all."""
    if config.ENV.audits_conversations:
        # Why: several auditors at once, each a model process, do not fit the default container.
        scalingo.start_one_off("python -m web.audit_night", size="L")


@contextmanager
def alerted(what: str):
    """Says in the alert channel that `what` failed, with the class of the error alone, and lets the error go on."""
    try:
        yield
    except Exception as error:
        # Why: nobody reads the container's logs; the class alone, since the text may quote a conversation.
        alerts.notify_alert_channel(
            f":x: Audit des conversations : {what} a échoué ({type(error).__name__}), voir les journaux du conteneur."
        )
        raise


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
    try:
        if not args.only_weekly:
            with alerted("la nuit"):
                run = audit_run.nightly(policy, args.after, args.last)
            logger.info("audit: %s", f"run {run.id} {run.status}, {run.stats}" if run else "no nightly run")
    finally:
        # Why: the weekly pass reads the findings already recorded; a failed night does not cost the week its pass.
        if args.weekly or args.only_weekly or utcnow().weekday() == 0:
            with alerted("la passe hebdomadaire"):
                run = audit_weekly.weekly(policy)
            logger.info("audit: %s", f"weekly run {run.id}, {run.stats}" if run else "no weekly run")


if __name__ == "__main__":
    main()
