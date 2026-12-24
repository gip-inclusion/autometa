"""Audite les conversations de la nuit. Périodique."""

from web.audit_night import tonight
from web.cron_task import run

if __name__ == "__main__":
    run(tonight)
