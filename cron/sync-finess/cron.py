"""Recharge le référentiel FINESS des établissements quand data.gouv en publie une nouvelle édition. Périodique."""

from lib.finess import main
from web.cron_task import run

if __name__ == "__main__":
    run(main)
