"""Historique de l'utilisateur courant : chercher dans ses échanges et ses appels d'outils passés, relire un passage."""

import argparse
import json
import re
import sys

from sqlalchemy.exc import OperationalError

from web import access, audit_marks, config
from web.database import store
from web.helpers import CONV_ID, validate_conv_id

EXCHANGES = ("user", "assistant", "report")
# Why: d'une conversation demandée depuis Slack, le sujet est souvent dans le fil cité plus que dans la demande.
SEARCHED = (*EXCHANGES, "slack_context")


def cited_conversation(cited: str, user_email: str, here_alone: bool):
    """La conversation que désigne un identifiant complet ou une adresse ; sort en erreur si aucune ou si elle reste close."""
    cited = cited.strip()
    # Why: comme les routes de partage, une conversation ne s'ouvre que par son identifiant complet, jamais par un
    # préfixe ; 8 caractères ne la désignent que dans une de ses adresses, pas comme un mot (`datasets`) ; et une
    # adresse, sur n'importe quel site, ne compte que si elle désigne une conversation.
    ids = (
        [cited]
        if validate_conv_id(cited)
        else re.findall(rf"/(?:c/|explorations/|explorations\?conv=)({CONV_ID.pattern})(?![\w-])", cited)
    )
    conversation = next(filter(None, (store.get_conversation(i, include_messages=False) for i in ids)), None)
    # Why: l'agent relit pour la personne du tour ce qu'elle lirait sans être admin ; une conversation privée dont
    # elle n'est pas membre se dit introuvable, comme une conversation qui n'existe pas.
    if not conversation or not access.can_read_as_anyone(conversation, user_email):
        print(f"Error: conversation not found: {cited}", file=sys.stderr)
        sys.exit(1)
    if conversation.access == access.RESTRICTED and not here_alone:
        print(
            "Error: private conversation: it is only reread from a private conversation of yours alone", file=sys.stderr
        )
        sys.exit(1)
    return conversation


def audit_note(mark: audit_marks.Mark, indent: str = "") -> tuple[str, str]:
    """Pour un message dont l'audit a corrigé ou signalé un point : une étiquette, et les corrections, une par ligne."""
    # Why: mesuré au rejeu, dire de chaque passage s'il a été audité fait écarter à l'agent des acquis justes ; une
    # étiquette ne vise qu'un point du message, et un signalement non vérifié invite à revérifier, sans rien retirer.
    if mark.level == "flagged":
        return " [un point signalé par l'audit, non vérifié : revérifier la méthode avant de la reprendre]", ""
    # Why: dire qu'un point est faux sans dire lequel ferait douter de tout le message.
    if mark.level != "invalidated" or not mark.corrections:
        return "", ""
    lines = [f"\n{indent}Correction de l'audit : " + re.sub(r"\s+", " ", c) for c in mark.corrections]
    return " [un point corrigé par l'audit]", "".join(lines)


def print_messages(messages, corrected: bool) -> None:
    # Why: les constats de l'audit sont réservés aux admins ; leur correction ne se montre qu'à l'auteur de la
    # conversation, pas à qui la lit par son lien.
    marks = audit_marks.marks(message.id for message in messages) if corrected else {}
    for message in messages:
        content = message.content
        if message.type == "tool_use":
            try:
                content = json.dumps(json.loads(content).get("input"), ensure_ascii=False)
            except ValueError, AttributeError:
                content = content[:6000]
        elif message.type == "tool_result":
            content = content[:1500]
        # Why: un message cité, ou une sortie d'outil, ne doit pas pouvoir se faire passer pour l'en-tête d'un autre ni pour une
        # correction de l'audit.
        content = re.sub(r"(?m)^(?=--- #|Correction de l'audit)", "│ ", content)
        label, corrections = audit_note(marks[message.id]) if corrected else ("", "")
        print(
            f"\n--- #{message.position} {message.type} {message.timestamp:%Y-%m-%d %H:%M}{label}{corrections}\n{content}"
        )


def outcome(output: str | None) -> str:
    """L'issue d'un appel d'outil d'après le début de sa sortie ; inconnue quand aucune sortie n'est sûrement la sienne."""
    if output is None:
        return " [issue inconnue]"
    # Why: l'issue dite par le CLI fait foi ; les sorties écrites avant qu'elle soit gardée se jugent aux deux seules
    # traces qui, mesurées sur des sorties réelles, désignent neuf fois sur dix un échec.
    told = re.search(r'"is_error": (true|false)', output[:200])
    failed = (
        told.group(1) == "true" if told else re.search(r"Exit code [1-9]|Traceback \(most recent call last\)", output)
    )
    return " [échec]" if failed else " [ok]"


def search(text: str, types: tuple[str, ...], user_email: str, here_alone: bool) -> None:
    words = list(dict.fromkeys(re.findall(r"\w+", text)))
    hits = store.search_passages(words, user_email, types, config.agent_conversation_id(), private=here_alone)
    if not hits:
        print(
            "Aucun passage pour ces mots. Cela ne prouve pas que l'historique ne contient rien sur le sujet : "
            "réessayer avec d'autres mots (synonymes, noms de tables ou de colonnes), avec --search ou --queries."
        )
        return
    by_conversation: dict[str, list] = {}
    for hit in hits:
        by_conversation.setdefault(hit.conversation_id, []).append(hit)
    shown = {cid: found[:3] for cid, found in list(by_conversation.items())[:8]}
    details = store.passage_details([hit.id for found in shown.values() for hit in found], words)
    marks = audit_marks.marks(details)
    print("Passages les plus proches, les plus récents favorisés. Chaque passage porte sa date.")
    for cid, found in shown.items():
        dates = [hit.timestamp for hit in by_conversation[cid]]
        print(
            f"\n/c/{cid}  {found[0].title or 'Sans titre'}  "
            f"({len(dates)} passages, du {min(dates):%Y-%m-%d} au {max(dates):%Y-%m-%d})"
        )
        for hit in found:
            detail = details[hit.id]
            status = outcome(detail.output) if hit.type == "tool_use" else ""
            label, corrections = audit_note(marks[hit.id], indent="    ")
            snippet = " ".join(detail.snippet.split())
            print(f"  #{detail.position} {hit.timestamp:%Y-%m-%d} {hit.type}{status}{label} : {snippet}{corrections}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--search", metavar="TEXT", help="Passages of the user's past exchanges, best matches first")
    action.add_argument("--queries", metavar="TEXT", help="Past tool calls (SQL, API calls, files read), with outcome")
    action.add_argument("--read", metavar="LINK", help="Read the messages around a position (with --at)")
    action.add_argument("--show", metavar="LINK", help="Print the exchanges of a whole conversation")
    parser.add_argument("--at", type=int, help="Message position given by --search or --queries")
    parser.add_argument("--span", type=int, default=4, help="Messages read before and after --at")
    args = parser.parse_args()
    text = args.search if args.search is not None else args.queries
    if text is not None and not re.search(r"\w", text):
        parser.error("--search and --queries need at least one word")

    user_email = config.agent_user_email()
    if not user_email:
        print("Error: missing env var AUTOMETA_USER_EMAIL", file=sys.stderr)
        sys.exit(2)

    # Why: ce que l'outil écrit reste dans la conversation du tour. Rien d'une conversation privée n'y entre, sauf si
    # la personne est seule à la lire : privée, à elle, sans autre membre.
    here_alone = access.alone(
        store.get_conversation(config.agent_conversation_id() or "", include_messages=False), user_email
    )
    if text is not None:
        try:
            search(text, SEARCHED if args.search is not None else ("tool_use",), user_email, here_alone)
        except OperationalError as error:
            # 57014 : requête annulée, ici par le délai que le store fixe à la recherche.
            if error.orig.pgcode != "57014":
                raise
            print(
                "Recherche interrompue : elle a dépassé le délai accordé. L'historique n'a pas été lu : ne pas en "
                "conclure qu'il ne contient rien sur le sujet. Relire plutôt une conversation de la liste avec --show."
            )
            sys.exit(1)
    elif args.read:
        if args.at is None:
            parser.error("--read needs --at, the position given by --search or --queries")
        conversation = cited_conversation(args.read, user_email, here_alone)
        first, last = max(args.at - args.span, 1), args.at + args.span
        # Why: les appels d'outils, leurs sorties et le fil Slack ne se relisent que dans ses propres conversations ;
        # d'une conversation citée par son lien, seuls les échanges se lisent, comme avec --show.
        own = conversation.user_id == user_email
        types = (*SEARCHED, "tool_use", "tool_result") if own else EXCHANGES
        print(f"# {conversation.title or 'Sans titre'} — messages #{first} à #{last}")
        print_messages(store.read_messages(conversation.id, types, first, last), corrected=own)
    else:
        conversation = cited_conversation(args.show, user_email, here_alone)
        print(f"# {conversation.title or 'Sans titre'} ({conversation.user_id})")
        # Why: les appels d'outils et leurs sorties noieraient les échanges, que l'agent tronque au-delà d'une taille.
        print_messages(store.read_messages(conversation.id, EXCHANGES), corrected=conversation.user_id == user_email)


if __name__ == "__main__":
    main()
