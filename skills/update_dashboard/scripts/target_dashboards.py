"""Choisit d'un coup les tableaux de bord qu'une demande groupée modifie, une fois leur liste acceptée."""

import argparse
import json
import sys

from web import config, dashboard_target


def main() -> None:
    parser = argparse.ArgumentParser(description="Choose the dashboards that the current request changes.")
    parser.add_argument("--slugs", required=True, help="Comma-separated slugs, as the user accepted them")
    args = parser.parse_args()

    conversation_id = config.agent_conversation_id()
    if not conversation_id:
        print("Error: missing env vars: AUTOMETA_CONVERSATION_ID", file=sys.stderr)
        sys.exit(2)
    slugs = [slug.strip() for slug in args.slugs.split(",") if slug.strip()]
    if len(slugs) < 2:
        parser.error("--slugs is for several dashboards; for one, update_dashboard.py chooses it")
    try:
        dashboard_target.choose(conversation_id, slugs, replace=True)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"targets": slugs}))


if __name__ == "__main__":
    main()
