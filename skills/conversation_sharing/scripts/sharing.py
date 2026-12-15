"""CLI: who has access to a conversation; propose to add, remove, set or leave, and make it after the person's yes."""

import argparse
import json
import sys

from lib import conversation_sharing


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    helps = {
        "show": "le réglage et les membres",
        "add": "proposer d'ajouter des personnes connues, par nom, mention ou adresse",
        "remove": "proposer de retirer des membres",
        "add-thread": "proposer comme membres celles et ceux qui ont écrit dans un fil Slack",
        "set": "proposer de régler qui lit et qui écrit",
        "leave": "proposer à la personne de se retirer elle-même",
    }
    for name, help_text in helps.items():
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--conversation", help="lien ou identifiant ; la conversation en cours par défaut")
        if name in ("add", "remove"):
            sub.add_argument("people", nargs="+", metavar="PERSONNE")
        if name == "add-thread":
            sub.add_argument("--thread", help="lien du fil Slack ; celui dont la conversation est née par défaut")
        if name == "set":
            sub.add_argument("level", choices=conversation_sharing.offered())
    confirm = commands.add_parser("confirm", help="faire un changement proposé, après le oui de la personne")
    confirm.add_argument("proposal")
    args = parser.parse_args(argv)

    actions = {
        "show": lambda: conversation_sharing.show(args.conversation),
        "add": lambda: conversation_sharing.change("add", args.conversation, people=args.people),
        "remove": lambda: conversation_sharing.change("remove", args.conversation, people=args.people),
        "add-thread": lambda: conversation_sharing.add_thread(args.conversation, args.thread),
        "set": lambda: conversation_sharing.change("set", args.conversation, level=args.level),
        "leave": lambda: conversation_sharing.change("leave", args.conversation),
        "confirm": lambda: conversation_sharing.confirm(args.proposal),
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
