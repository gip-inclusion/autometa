"""Update dashboard skill — thin wrapper over lib.dashboards.update_dashboard."""

import argparse
import json
import sys

from lib.dashboards import DashboardNotFound, update_dashboard
from lib.variants import add_variant, list_variants, remove_variant, set_obfuscation, validate_variant
from web import config, dashboard_target
from web.cron import get_app_runs
from web.database import store
from web.publications import list_publications


def _require_runtime_context() -> tuple[str, str]:
    conversation_id = config.agent_conversation_id()
    user_email = config.agent_user_email()
    missing = [
        name
        for name, value in (("AUTOMETA_CONVERSATION_ID", conversation_id), ("AUTOMETA_USER_EMAIL", user_email))
        if not value
    ]
    if missing:
        print(f"Error: missing env vars: {', '.join(missing)}", file=sys.stderr)
        sys.exit(2)
    return conversation_id, user_email


def _bool_arg(value: str) -> bool:
    if value.lower() in ("true", "yes", "1"):
        return True
    if value.lower() in ("false", "no", "0"):
        return False
    raise argparse.ArgumentTypeError(f"expected true|false, got {value!r}")


def _csv(value: str) -> list[str]:
    return [t.strip() for t in value.split(",") if t.strip()]


def _variant_arg(value: str) -> tuple[str, str]:
    key, sep, label = value.partition("=")
    if not sep or not key.strip() or not label.strip():
        raise argparse.ArgumentTypeError(f"expected CLÉ=LIBELLÉ, got {value!r}")
    return key.strip(), label.strip()


def main() -> None:
    parser = argparse.ArgumentParser(description="Update an existing dashboard.")
    parser.add_argument("--slug", required=True, help="Slug of the dashboard to update")
    parser.add_argument("--title")
    parser.add_argument("--description")
    parser.add_argument("--website")
    parser.add_argument("--category")
    parser.add_argument("--add-tags", type=_csv, default=None)
    parser.add_argument("--remove-tags", type=_csv, default=None)
    parser.add_argument("--set-tags", type=_csv, default=None)
    parser.add_argument("--has-cron", type=_bool_arg, default=None)
    parser.add_argument("--has-api-access", type=_bool_arg, default=None)
    parser.add_argument("--has-persistence", type=_bool_arg, default=None)
    parser.add_argument("--cron-schedule", help="Cadence: daily, weekly or monthly (or the equivalent preset crontab)")
    parser.add_argument("--cron-timeout", type=int, help="Cron run timeout in seconds")
    parser.add_argument(
        "--add-variant",
        type=_variant_arg,
        action="append",
        default=[],
        metavar="CLÉ=LIBELLÉ",
        help="Déclare une déclinaison (répétable) ; le jeton du lien est la clé, ou un UUID si obfusqué",
    )
    parser.add_argument(
        "--obfuscate-variants",
        type=_bool_arg,
        default=None,
        help="true : jetons UUID, false : jeton = clé ; les déclinaisons existantes changent de jeton",
    )
    parser.add_argument(
        "--remove-variant", action="append", default=[], metavar="CLÉ", help="Retire une déclinaison (répétable)"
    )
    archive_group = parser.add_mutually_exclusive_group()
    archive_group.add_argument("--archive", action="store_true")
    archive_group.add_argument("--unarchive", action="store_true")
    parser.add_argument(
        "--show", action="store_true", help="Print owner, flags, last cron runs, publications and variants, then exit"
    )
    parser.add_argument(
        "--replace-target",
        action="store_true",
        help="Change this dashboard instead of the one shown above the message; only after the user said yes to it",
    )
    args = parser.parse_args()

    if args.show and any(
        value != parser.get_default(key) for key, value in vars(args).items() if key not in ("slug", "show")
    ):
        parser.error("--show only reads: drop the other options")

    if args.show:
        dashboard = store.get_dashboard(args.slug)
        if dashboard is None:
            print(f"Error: dashboard not found: {args.slug}", file=sys.stderr)
            sys.exit(1)
        # Why: l'erreur d'un passage en échec est à la fin de sa sortie.
        dashboard["cron_runs"] = [
            {**run, "output": (run["output"] or "")[-1000:]} for run in get_app_runs(args.slug, 5)
        ]
        dashboard["publications"] = list_publications(args.slug)
        dashboard["variants"] = list_variants(args.slug)
        print(json.dumps(dashboard, default=str, ensure_ascii=False, indent=2))
        return

    conversation_id, user_email = _require_runtime_context()

    is_archived: bool | None = None
    if args.archive:
        is_archived = True
    elif args.unarchive:
        is_archived = False

    try:
        dashboard_target.choose(
            conversation_id, [args.slug], replace=args.replace_target, by_variant=bool(args.add_variant)
        )
        result = update_dashboard(
            slug=args.slug,
            updater_email=user_email,
            in_conversation_id=conversation_id,
            title=args.title,
            description=args.description,
            website=args.website,
            category=args.category,
            add_tags=args.add_tags,
            remove_tags=args.remove_tags,
            set_tags=args.set_tags,
            has_cron=args.has_cron,
            has_api_access=args.has_api_access,
            has_persistence=args.has_persistence,
            cron_schedule=args.cron_schedule,
            cron_timeout=args.cron_timeout,
            is_archived=is_archived,
        )
        # Why: chaque add_variant commite seul ; un doublon détecté en seconde position laisserait
        # le lot à moitié appliqué. Tout est vérifié avant la première écriture.
        declared = {v["key"] for v in list_variants(args.slug)} if args.add_variant else set()
        for key, label in args.add_variant:
            validate_variant(key, label)
            if key in declared:
                raise ValueError(f"déclinaison déjà déclarée : {key}")
            declared.add(key)
        retokenized = [] if args.obfuscate_variants is None else set_obfuscation(args.slug, args.obfuscate_variants)
        for key, label in args.add_variant:
            add_variant(args.slug, key, label)
        removed = [key for key in args.remove_variant if remove_variant(args.slug, key)]
        for key in set(args.remove_variant) - set(removed):
            print(f"Warning: déclinaison inconnue, rien retiré : {key}", file=sys.stderr)
        notices = []
        active = list_publications(args.slug) if retokenized or removed else []
        if retokenized:
            live = ", ".join(
                f"publish_dashboard refresh --publication-id {p['publication_id']} ({p['url']})"
                for p in active
                if not p["refresh_paused_at"]
            )
            paused = ", ".join(f"{p['publication_id']} ({p['url']})" for p in active if p["refresh_paused_at"])
            notices.append(
                f"Jetons changés pour {len(retokenized)} déclinaison(s) : les anciens liens ne fonctionnent plus, "
                "leurs fichiers de données ont suivi."
                + (
                    f" Le lien public garde l'ancien jeton jusqu'au prochain rafraîchissement — à proposer : {live}."
                    if live
                    else ""
                )
                + (f" Rafraîchissement en pause, donc sans borne : {paused}." if paused else "")
            )
        if removed and active:
            urls = ", ".join(p["url"] for p in active)
            paused = ", ".join(p["url"] for p in active if p["refresh_paused_at"])
            notices.append(
                f"Déclinaison(s) retirée(s) : {', '.join(removed)}. Le lien public reste en ligne jusqu'au "
                f"prochain rafraîchissement de la publication ({urls})."
                + (f" Rafraîchissement en pause, donc sans borne, sur : {paused}." if paused else "")
            )
        for notice in notices:
            print(f"Notice: {notice}", file=sys.stderr)
    except DashboardNotFound as exc:
        print(f"Error: dashboard not found: {exc}", file=sys.stderr)
        sys.exit(1)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    output = {
        "slug": result.slug,
        "originating_user_email": result.originating_user_email,
        "updater_email": result.updater_email,
        "fields_changed": result.fields_changed,
        "directory": f"data/interactive/{result.slug}",
        "conventions_doc_path": "docs/interactive-dashboards.md",
    }
    if args.add_variant or args.remove_variant or retokenized:
        output["variants"] = list_variants(args.slug)
        output["notices"] = notices
    print(json.dumps(output))


if __name__ == "__main__":
    main()
