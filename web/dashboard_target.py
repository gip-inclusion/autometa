"""La cible d'une demande : le tableau de bord que l'agent peut modifier, ouvert par la personne ou choisi par l'agent."""

import json

from web.database import store


class TargetHeld(ValueError):
    """Une autre cible est en place : c'est à la personne de dire si l'on en change."""


def targets(conv_id: str) -> list[str]:
    """Les slugs que la dernière question vise : ceux que l'agent a choisis depuis, sinon le tableau ouvert à côté."""
    found = []
    for message in store.get_messages_since(conv_id, store.last_user_message_id(conv_id)):
        if message.type == "dashboard_context":
            found = [json.loads(message.content)["slug"]]
        elif message.type == "dashboard_target":
            found = [chosen["slug"] for chosen in json.loads(message.content)["dashboards"]]
    return found


def choose(conv_id: str, slugs: list[str], replace: bool = False) -> None:
    """Fait de ces tableaux la cible de la demande ; refuse d'en écarter une autre sans `replace`."""
    known = store.name_dashboards(slugs)
    if unknown := [slug for slug in slugs if slug not in known]:
        raise ValueError(f"tableau de bord inconnu : {', '.join(unknown)}")
    held = targets(conv_id)
    if set(slugs) <= set(held):
        return
    if held and not replace:
        shown = ", ".join(f"« {named.title} » ({slug})" for slug, named in store.name_dashboards(held).items())
        raise TargetHeld(
            f"la cible de cette conversation est {shown}. Ne rien modifier : demander à la personne si elle veut "
            "passer à l'autre tableau, et ne relancer avec --replace-target qu'après son oui, dans un message ultérieur"
        )
    chosen = [{"slug": slug, "title": known[slug].title} for slug in dict.fromkeys(slugs)]
    store.add_message(conv_id, "dashboard_target", json.dumps({"dashboards": chosen}, ensure_ascii=False))


def add_created(conv_id: str, slug: str) -> None:
    """Fait d'un tableau tout juste créé la cible, avec ceux créés ou choisis depuis la même question."""
    since = store.get_messages_since(conv_id, store.last_user_message_id(conv_id))
    chosen = targets(conv_id) if any(message.type == "dashboard_target" for message in since) else []
    choose(conv_id, [*chosen, slug], replace=True)
