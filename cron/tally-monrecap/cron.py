"""Nouvelles réponses du formulaire de satisfaction Mon Récap. Périodique."""

from lib.tally_monrecap import main
from web.cron_task import run

if __name__ == "__main__":
    run(main)
