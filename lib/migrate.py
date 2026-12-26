"""Run alembic migrations on deploy."""

import logging
import subprocess
import sys
import time

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from web.alerts import notify_alert_channel
from web.db import get_engine

logger = logging.getLogger(__name__)

# Why: une review app est déployée pendant que son addon Postgres démarre encore
DATABASE_WAIT_SECONDS = 90
DATABASE_RETRY_SECONDS = 3


def wait_for_database(timeout: float = DATABASE_WAIT_SECONDS) -> bool:
    """Attend que la base accepte les connexions, le temps qu'un addon fraîchement créé démarre."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            with get_engine().connect() as connection:
                connection.execute(text("SELECT 1"))
            return True
        except OperationalError as exc:
            if time.monotonic() >= deadline:
                logger.error("database still unreachable after %ss: %s", timeout, exc)
                return False
            logger.info("database not ready yet, retrying in %ss", DATABASE_RETRY_SECONDS)
            time.sleep(DATABASE_RETRY_SECONDS)


def main() -> int:
    if not wait_for_database():
        logger.error("Deploy migration aborted: database never became reachable")
        notify_alert_channel(":x: Migration de déploiement abandonnée : la base n'a jamais répondu.")
        return 1
    result = subprocess.run(["alembic", "upgrade", "head"])
    if result.returncode != 0:
        logger.error("alembic upgrade head failed (exit code %s)", result.returncode)
        notify_alert_channel(f":x: Migration de déploiement en échec : alembic est sorti en code {result.returncode}.")
    return result.returncode


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    sys.exit(main())
