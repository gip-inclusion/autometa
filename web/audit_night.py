"""The audit's night: the weekly pass when this week's is still to do, the conversations, then the reports."""

import argparse
import logging
from collections.abc import Callable

from web import alerts, audit_reports, audit_run, audit_weekly, config
from web.audit_run import Policy

logger = logging.getLogger(__name__)


def tonight() -> None:
    """The night's audit, run by the cron task where conversations are audited at all."""
    if config.ENV.audits_conversations:
        night(Policy())


def alerted(what: str, step: Callable, *args):
    """What `step` returns; when it fails, says so in the alert channel and raises an error that names the class alone."""
    try:
        return step(*args)
    except Exception as error:  # noqa: BLE001 # Why: raised again below, without its text.
        failure = f"{what} a échoué ({type(error).__name__})"
    # Why: any signed-in user reads the task's output on /cron, and the error may quote a conversation; an error raised
    # inside the `except`, here or by Slack, would carry it along as its context.
    alerts.notify_alert_channel(f":x: Audit des conversations : {failure}.")
    raise RuntimeError(failure)


def night(
    policy: Policy, after: int | None = None, last: int | None = None, weekly: bool = False, only_weekly: bool = False
) -> None:
    """The weekly pass when asked or still to do this week, then the conversations and the reports."""
    try:
        # Why: before the night's batches, which fill the usage window the pass needs and could put it off for ever.
        if weekly or only_weekly or audit_weekly.overdue():
            run = alerted("la passe hebdomadaire", audit_weekly.weekly, policy)
            logger.info("audit: %s", f"weekly run {run.id} {run.status}" if run else "no weekly run")
    finally:
        # Why: a failed weekly pass does not cost the night its audit.
        if not only_weekly:
            try:
                run = alerted("la nuit", audit_run.nightly, policy, after, last)
                # Why: the stats name conversations, and the task's output is open to any signed-in user.
                logger.info("audit: %s", f"run {run.id} {run.status}" if run else "no nightly run")
            finally:
                # Why: nor does a failed night of conversations cost the reports theirs.
                run = alerted("l'audit des rapports", audit_reports.nightly, policy)
                logger.info("audit: %s", f"reports run {run.id} {run.status}" if run else "no reports run")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("database", "metabase"), default="database")
    parser.add_argument("--after", type=int, help="le message après lequel commencer, quand aucun run n'existe")
    parser.add_argument("--last", type=int, help="le dernier message de la fenêtre")
    parser.add_argument("--unaudited", action="store_true", help="clore la fenêtre sans l'auditer")
    parser.add_argument("--weekly", action="store_true", help="faire la passe hebdomadaire quel que soit le jour")
    parser.add_argument(
        "--only-weekly", action="store_true", help="la passe hebdomadaire seule, sans run nocturne ni rapports"
    )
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
