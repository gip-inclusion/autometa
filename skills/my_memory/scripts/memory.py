"""CLI: show, change or propose to change the memory of the person the turn runs for."""

import argparse
import json
import sys
from datetime import date

from web import config, memories


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="montrer la mémoire")
    for prefix, said in (("", ""), ("propose-", "proposer, par une carte : ")):
        adding = commands.add_parser(f"{prefix}add", help=f"{said}ajouter un souvenir")
        editing = commands.add_parser(f"{prefix}edit", help=f"{said}modifier, dater ou prolonger un souvenir")
        removing = commands.add_parser(f"{prefix}remove", help=f"{said}supprimer un souvenir")
        for sub in (editing, removing):
            sub.add_argument("memory_id", type=int, metavar="NUMÉRO")
        for sub, required in ((adding, True), (editing, False)):
            sub.add_argument("--section", choices=memories.SECTIONS, required=required)
            sub.add_argument("--text", required=required, help="une phrase, 300 caractères au plus")
            sub.add_argument("--expires", dest="expires_at", type=date.fromisoformat, metavar="AAAA-MM-JJ")
        editing.add_argument("--no-expiry", action="store_true", help="retirer l'échéance")
    given = vars(parser.parse_args(argv))

    command, turn = given.pop("command"), (config.agent_conversation_id(), config.agent_user_email())
    try:
        if command == "show":
            print(memories.show(*turn))
            return 0
        operation = {"add": "add", "edit": "replace", "remove": "remove"}[command.removeprefix("propose-")]
        direct = not command.startswith("propose-")
        out = memories.change(*turn, memories.Change(operation, **given), direct=direct)
    except memories.Refused as refusal:
        print(f"refusé : {refusal}", file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
