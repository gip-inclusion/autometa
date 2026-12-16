"""Rafraîchit data.json. Tourne périodiquement via /cron."""

import datetime
import json

from lib.dashboard_api import query_matomo

# `lib.dashboard_api` est le seul module du dépôt qu'un dashboard a le droit d'importer : c'est le
# contrat sur lequel l'application s'engage. Tout le reste (lib.query, web.db, web.config) est
# interne et peut changer sans préavis — l'import est refusé à l'enregistrement et signalé au cron.

# Ce cron ne lit et n'écrit que dans le dossier de son propre dashboard. En production
# il tourne isolé dans un répertoire temporaire — les autres dashboards n'existent pas
# à côté de lui. Ne jamais lire ../autre-dashboard/ ni /app/data/interactive/autre/ :
# ces chemins ne résolvent rien. Si des données d'un autre dashboard sont nécessaires,
# les régénérer ici depuis la source primaire (Matomo, Metabase, GitHub…).


def to_rows(months: dict[str, list[dict]], current_month: str) -> list[dict]:
    """Une ligne par mois terminé et par appareil ; le mois en cours, incomplet, se lirait comme une chute."""
    return [
        {"month": month, "device": item["label"], "visits": item["nb_visits"]}
        for month, items in months.items()
        if month < current_month
        for item in items
    ]


def main() -> None:
    # TODO : remplacer par la requête du dashboard — query_matomo, query_metabase,
    # query_autometa_tables, query_data_inclusion, query_datadog, count_datadog, sample_datadog ou query_storage.
    result = query_matomo(
        "inclusion", "DevicesDetection.getType", {"idSite": 117, "period": "month", "date": "last25", "language": "fr"}
    )
    if not result.success:
        raise SystemExit(f"Requête en échec : {result.error}")

    today = datetime.date.today()
    data = {
        "metadata": {
            "generated_at": today.isoformat(),
            # Déduit du calendrier, pas des données : c'est ce qui rend visible une panne des derniers mois.
            "last_month": f"{today.replace(day=1) - datetime.timedelta(days=1):%Y-%m}",
            "source": "Matomo API - DevicesDetection.getType",
        },
        # Au-delà de 10 000 lignes, agréger ici plutôt que dans la page.
        "rows": to_rows(result.data, f"{today:%Y-%m}"),
    }
    with open("data.json", "w") as f:
        json.dump(data, f, indent=2)


if __name__ == "__main__":
    main()
