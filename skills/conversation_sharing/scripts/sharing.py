"""CLI: who has access to a conversation; add, remove, set and leave for the person the turn runs for."""

import argparse
import json
import sys

from lib import conversation_sharing as sharing


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    helps = {
        "show": "le réglage et les membres",
        "add": "ajouter des personnes connues, par nom, mention ou adresse",
        "remove": "retirer des membres",
        "add-thread": "proposer comme membres celles et ceux qui ont écrit dans un fil Slack",
        "set": "régler qui lit et qui écrit",
        "leave": "la personne se retire elle-même",
    }
    for name, help_text in helps.items():
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--conversation", help="lien ou identifiant ; la conversation en cours par défaut")
        if name in ("add", "remove"):
            sub.add_argument("people", nargs="+", metavar="PERSONNE")
        if name == "add-thread":
            sub.add_argument("--thread", help="lien du fil Slack ; celui dont la conversation est née par défaut")
        if name == "set":
            sub.add_argument("level", choices=sorted(sharing.LEVELS))
    confirm = commands.add_parser("confirm", help="faire un changement proposé, après le oui de la personne")
    confirm.add_argument("proposal")
    args = parser.parse_args(argv)

    actions = {
        "show": lambda: sharing.show(args.conversation),
        "add": lambda: sharing.change("add", args.conversation, people=args.people),
        "remove": lambda: sharing.change("remove", args.conversation, people=args.people),
        "add-thread": lambda: sharing.add_thread(args.conversation, args.thread),
        "set": lambda: sharing.change("set", args.conversation, level=args.level),
        "leave": lambda: sharing.change("leave", args.conversation),
        "confirm": lambda: sharing.confirm(args.proposal),
    }
    try:
        out = actions[args.command]()
    except (ValueError, PermissionError, RuntimeError) as exc:
        print(f"refusé : {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
