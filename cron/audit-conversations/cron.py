"""Lance l'audit des conversations dans un conteneur à lui. Périodique."""

from web.audit_night import launch
from web.cron_task import run

if __name__ == "__main__":
    run(launch)
