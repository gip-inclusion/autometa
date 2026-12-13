"""Historique de l'utilisateur courant : chercher dans ses conversations, relire une conversation citée par son lien."""

import argparse
import re
import sys

from sqlalchemy import true

from web import access, config
from web.database import store
from web.helpers import CONV_ID, validate_conv_id
from web.models import Conversation


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--search", metavar="TEXT", help="Current user's conversations containing every word")
    action.add_argument("--show", metavar="LINK", help="Print a conversation from its link or its id")
    args = parser.parse_args()
    if args.search is not None and not args.search.split():
        parser.error("--search needs at least one word")

    user_email = config.agent_user_email()
    if not user_email:
        print("Error: missing env var AUTOMETA_USER_EMAIL", file=sys.stderr)
        sys.exit(2)

    # Why: ce que l'outil écrit reste dans la conversation du tour. Rien d'une conversation privée n'y entre, sauf si
    # la personne est seule à la lire : privée, à elle, sans autre membre.
    here = store.get_conversation(config.agent_conversation_id() or "", include_messages=False)
    alone = here and here.access == access.RESTRICTED and access.is_owner(here, user_email) and not here.members

    if args.show:
        cited = args.show.strip()
        # Why: comme les routes de partage, une conversation ne s'ouvre que par son identifiant complet, jamais par un
        # préfixe ; 8 caractères ne la désignent que dans une de ses adresses, pas comme un mot (`datasets`) ; et une
        # adresse, sur n'importe quel site, ne compte que si elle désigne une conversation.
        ids = (
            [cited]
            if validate_conv_id(cited)
            else re.findall(rf"/(?:c/|explorations/|explorations\?conv=)({CONV_ID.pattern})(?![\w-])", cited)
        )
        conversation = next(filter(None, (store.get_conversation(i, include_messages=True) for i in ids)), None)
        # Why: l'agent relit pour la personne du tour ce qu'elle lirait sans être admin ; une conversation privée dont
        # elle n'est pas membre se dit introuvable, comme une conversation qui n'existe pas.
        if not conversation or not access.can_read_as_anyone(conversation, user_email):
            print(f"Error: conversation not found: {args.show}", file=sys.stderr)
            sys.exit(1)
        if conversation.access == access.RESTRICTED and not alone:
            print(
                "Error: private conversation: it is only reread from a private conversation of yours alone",
                file=sys.stderr,
            )
            sys.exit(1)
        print(f"# {conversation.title or 'Sans titre'} ({conversation.user_id})")
        # Why: les appels d'outils et leurs sorties noieraient les échanges, que l'agent tronque au-delà d'une taille.
        for message in (m for m in conversation.messages if m.type in ("user", "assistant", "report")):
            print(f"\n--- {message.type} {message.created_at:%Y-%m-%d %H:%M}\n{message.content}")
        return

    readable = true() if alone else Conversation.access != access.RESTRICTED
    ids = store.search_conversation_ids_by_keyword(args.search, readable, user_id=user_email, limit=20)
    for conversation, _ in store.list_ranked_conversations_with_tags(ids, readable, user_id=user_email):
        if conversation.id != config.agent_conversation_id():
            print(f"{conversation.updated_at:%Y-%m-%d}  /c/{conversation.id}  {conversation.title or ''}")


if __name__ == "__main__":
    main()
