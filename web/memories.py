"""La mémoire d'une personne : ce qu'elle veut qu'Autometa sache d'elle, écrit par elle ou gardé d'une proposition."""

import json
import logging
import re
from dataclasses import dataclass, replace
from datetime import date, datetime

from sqlalchemy import func, select

from lib.prompts import prompt
from web import access
from web.db import get_db
from web.helpers import now_local, to_local, utcnow
from web.llm import LLMError, generate_text
from web.models import Conversation, Memory, MemoryProposal, Message, Turn
from web.stores.conversations import insert_message

logger = logging.getLogger(__name__)

SECTIONS = {
    "who": "Qui je suis",
    "work": "Ce que je fais",
    "topics": "Mes sujets",
    "style": "Ma façon de travailler",
    "other": "Autre",
}
CEILING, WARNED_FROM, LONGEST = 4000, 3600, 300
SITE_ONLY = "la mémoire ne vaut que sur le site d'Autometa, pas dans une conversation venue de Slack"
READ_BY_OTHERS = "D'autres personnes peuvent lire cette conversation : elles verront ce qui suit."


class Refused(ValueError):
    """Ce que les règles de la mémoire refusent ; la raison se montre et se garde, elle ne cite aucun souvenir."""


@dataclass(frozen=True)
class Change:
    """Un changement demandé : ajouter, remplacer ou retirer un souvenir ; ce qui est vide reste comme avant."""

    operation: str
    memory_id: int | None = None
    section: str | None = None
    text: str | None = None
    expires_at: date | None = None
    no_expiry: bool = False


@dataclass(frozen=True)
class Asked:
    """La demande à laquelle l'agent répond : son tour, son auteur, si elle ouvre l'écriture, si d'autres la lisent."""

    turn_id: int
    who: str
    by_command: bool
    read_by_others: bool


def asked(session, conv_id: str | None, who: str | None) -> Asked:
    """La demande en cours dans cette conversation, lue en base ; refusée si elle n'est pas de cette personne."""
    conv = session.get(Conversation, conv_id or "")
    if conv is None:
        raise Refused("la mémoire se lit et se change depuis une conversation")
    if conv.origin == "slack":
        raise Refused(SITE_ONLY)
    turn = session.scalar(select(Turn).where(Turn.conversation_id == conv.id, Turn.status != "done"))
    # Why: une commande restée d'un tour précédent agirait sinon au nom de la personne qui a écrit depuis.
    if turn is None or not who or turn.user_email != who.lower():
        raise Refused("aucune demande de cette personne n'est en cours dans cette conversation")
    question = session.scalar(select(Message.content).where(Message.id == turn.question_id))
    by_command = re.match(r"/my_memory(?!\S)", question or "") is not None
    return Asked(turn.id, turn.user_email, by_command, not access.alone(conv, turn.user_email))


def own(session, who: str) -> list[Memory]:
    """Les souvenirs de cette personne, rubrique par rubrique, échus compris."""
    found = session.scalars(select(Memory).where(Memory.email == who).order_by(Memory.id))
    return sorted(found, key=lambda memory: list(SECTIONS).index(memory.section))


def active(session, who: str) -> list[Memory]:
    """Les souvenirs qui valent aujourd'hui."""
    return [memory for memory in own(session, who) if not over(memory.expires_at)]


def over(expires_at: date | None) -> bool:
    """Vrai une fois passé le dernier jour, à l'heure de Paris."""
    return expires_at is not None and expires_at < now_local().date()


def size(found: list[Memory]) -> int:
    return sum(len(memory.text) for memory in found)


def gauge(used: int) -> str:
    return f"{used:,} / {CEILING:,}".replace(",", " ") + " caractères"


def checked(text: str) -> str:
    """Le texte d'un souvenir, sans les espaces du bord ; refusé s'il ne tient pas sur une ligne ou est trop long."""
    text = text.strip()
    if not text:
        raise Refused("un souvenir ne peut pas être vide")
    if len(text.splitlines()) > 1:
        raise Refused("un souvenir tient sur une seule ligne")
    if len(text) > LONGEST:
        raise Refused(f"un souvenir fait au plus {LONGEST} caractères, celui-ci en fait {len(text)}")
    return text


def plain(text: str) -> str:
    return " ".join(text.lower().split())


def said_by(memory_id: int) -> Refused:
    return Refused(f"rien n'est ajouté : le souvenir n° {memory_id} le dit déjà")


def target(session, who: str, memory_id: int | None) -> Memory:
    found = session.scalar(select(Memory).where(Memory.id == memory_id, Memory.email == who))
    if found is None:
        raise Refused("souvenir introuvable")
    return found


def completed(session, who: str, change: Change) -> Change:
    """Le changement avec ce qu'il ne dit pas repris du souvenir visé ; refusé si ce qu'il dit est mal formé."""
    aimed = None if change.operation == "add" else target(session, who, change.memory_id)
    if change.operation == "remove":
        return change
    if change.expires_at and change.expires_at <= now_local().date():
        raise Refused("une échéance est un jour à venir, demain au plus tôt")
    if aimed is None:
        return replace(change, text=checked(change.text))
    if change == Change("replace", change.memory_id):
        raise Refused("rien à changer : donner un texte, une rubrique ou une échéance")
    return replace(
        change,
        section=change.section or aimed.section,
        text=aimed.text if change.text is None else checked(change.text),
        expires_at=None if change.no_expiry else change.expires_at or aimed.expires_at,
    )


def rewords(aimed: Memory | None, change: Change) -> bool:
    """Vrai si le changement dit quelque chose de neuf ; une échéance ou une rubrique seule ne se compare à rien."""
    return change.operation != "remove" and (aimed is None or aimed.text != change.text)


def judged(session, who: str, change: Change) -> Memory | None:
    """Le souvenir que ce changement vise, s'il en vise un ; refusé si la mémoire ne peut pas le recevoir."""
    aimed = None if change.operation == "add" else target(session, who, change.memory_id)
    if change.operation == "remove":
        return aimed
    if over(change.expires_at):
        raise Refused("l'échéance est passée : en donner une nouvelle")
    held = active(session, who)
    others = [memory for memory in held if memory is not aimed]
    for memory in others:
        if rewords(aimed, change) and plain(memory.text) == plain(change.text):
            raise said_by(memory.id)
    after = size(others) + len(change.text)
    # Why: deux adresses fusionnées peuvent dépasser le plafond ; raccourcir un souvenir doit alors rester possible.
    if after > max(CEILING, size(held)):
        raise Refused(f"mémoire pleine : ce changement la porterait à {gauge(after)} ; retirer ou raccourcir d'abord")
    return aimed


def write(session, who: str, change: Change, since: datetime | None = None) -> int:
    """Fait le changement et rend le numéro du souvenir ; refusé si le souvenir visé a changé depuis `since`."""
    # Why: deux ajouts de la même personne liraient chacun la taille d'avant l'autre ; ils passent l'un après l'autre.
    session.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"memory:{who}"))))
    aimed = judged(session, who, change)
    if aimed and since and aimed.updated_at > since:
        raise Refused("ce souvenir a été modifié depuis la proposition")
    if change.operation == "remove":
        session.delete(aimed)
        return aimed.id
    if aimed is None:
        aimed = Memory(email=who, created_at=utcnow())
        session.add(aimed)
    aimed.section, aimed.text, aimed.expires_at = change.section, change.text, change.expires_at
    aimed.updated_at = utcnow()
    session.flush()
    return aimed.id


def compared(text: str, others: list[tuple[int, str]]) -> tuple[int, str | None] | None:
    """Le souvenir qui recoupe ce texte, avec la phrase qui fusionne les deux ou rien s'il dit la même chose."""
    if not others:
        return None
    listed = "\n".join(f"[{memory_id}] {said}" for memory_id, said in others)
    try:
        answer = generate_text(prompt("memory_compare", memories=listed, text=text), max_tokens=300, timeout=30)
        found = json.loads(re.search(r"\{.*\}", answer, re.S)[0])
        if found["verdict"] == "new":
            return None
        memory_id = {memory_id: memory_id for memory_id, _ in others}[int(found["id"])]
    except (LLMError, ValueError, KeyError, TypeError, AttributeError) as error:
        # Why: le texte de l'erreur peut citer un souvenir.
        logger.warning("Souvenirs non comparés par le modèle : %s", type(error).__name__)
        return None
    if found["verdict"] != "overlap":
        return memory_id, None
    try:
        return memory_id, checked(str(found.get("merged") or ""))
    except Refused as refusal:
        raise Refused(
            f"rien n'est ajouté : ce fait recoupe le souvenir n° {memory_id}, et la phrase qui réunit les deux ne "
            f"convient pas ({refusal}) ; modifier plutôt le n° {memory_id}"
        ) from refusal


def change(conv_id: str | None, who: str | None, wanted: Change, direct: bool) -> dict:
    """Écrit le changement si la demande est la commande et que rien ne le recoupe ; sinon en fait une carte."""
    with get_db() as session:
        request = asked(session, conv_id, who)
        if direct and not request.by_command:
            raise Refused(
                "la mémoire ne s'écrit directement que si le message commence par /my_memory ; "
                "ici, seule une proposition est possible"
            )
        wanted = completed(session, request.who, wanted)
        new = rewords(judged(session, request.who, wanted), wanted)
        others = [(m.id, m.text) for m in active(session, request.who) if m.id != wanted.memory_id]
    twin = compared(wanted.text, others) if new else None
    if twin and twin[1] is None:
        raise said_by(twin[0])
    with get_db() as session:
        # Why: la comparaison prend des secondes ; la demande a pu finir ou être arrêtée entre-temps.
        request = asked(session, conv_id, who)
        if twin:
            old = target(session, request.who, twin[0])
            if (old.id, old.text) not in others:
                raise Refused(f"le souvenir n° {old.id} vient d'être modifié : recommencer")
            merged = Change("replace", old.id, old.section, twin[1], wanted.expires_at or old.expires_at)
            return propose(session, conv_id, request, merged) | {"overlaps": old.id}
        if not direct:
            return propose(session, conv_id, request, wanted)
        return {"status": "done", "memory": write(session, request.who, wanted)}


def propose(session, conv_id: str, request: Asked, wanted: Change) -> dict:
    """Pose dans la conversation la carte qui propose ce changement ; rien n'est écrit dans la mémoire."""
    judged(session, request.who, wanted)
    # Why: deux propositions lancées ensemble ne verraient pas la carte l'une de l'autre.
    session.scalar(select(Turn.id).where(Turn.id == request.turn_id).with_for_update())
    if session.scalar(select(MemoryProposal.id).where(MemoryProposal.turn_id == request.turn_id)):
        raise Refused("une réponse porte une carte au plus, et celle-ci en a déjà une")
    proposal = MemoryProposal(
        conversation_id=conv_id,
        turn_id=request.turn_id,
        proposed_to=request.who,
        operation=wanted.operation,
        memory_id=wanted.memory_id,
        section=wanted.section,
        text=wanted.text,
        expires_at=wanted.expires_at,
        status="pending",
        created_at=utcnow(),
    )
    session.add(proposal)
    session.flush()
    insert_message(
        session, session.get(Conversation, conv_id), "memory_proposal", json.dumps({"proposal": proposal.id})
    )
    return {"status": "proposed", "proposal": proposal.id}


def decide(proposal_id: int, who: str, keep: bool) -> str:
    """Garde ou ignore une proposition, une seule fois, pour la personne à qui elle est faite ; rend sa conversation."""
    with get_db() as session:
        proposal = session.get(MemoryProposal, proposal_id, with_for_update=True)
        if proposal is None:
            raise LookupError("proposition introuvable")
        if proposal.proposed_to != who.lower():
            raise PermissionError("cette proposition est faite à une autre personne")
        if proposal.status == "pending":
            proposal.status, proposal.decided_at = "kept" if keep else "ignored", utcnow()
            wanted = Change(
                proposal.operation, proposal.memory_id, proposal.section, proposal.text, proposal.expires_at
            )
            try:
                if keep:
                    write(session, proposal.proposed_to, wanted, since=proposal.created_at)
            except Refused as refusal:
                proposal.status, proposal.reason = "failed", str(refusal)
        return proposal.conversation_id


def cards(conv_id: str, proposal_ids: list[int], reader: str | None) -> dict[int, dict]:
    """Ce que montre la carte de chaque proposition encore connue, à cette personne, dans cette conversation."""
    if not proposal_ids:
        return {}
    with get_db() as session:
        # Why: le souvenir visé se lit tant que rien n'est décidé ; après, il porte le nouveau texte ou n'existe plus.
        rows = session.execute(
            select(MemoryProposal, Memory.text)
            .outerjoin(Memory, (Memory.id == MemoryProposal.memory_id) & (Memory.email == MemoryProposal.proposed_to))
            .where(MemoryProposal.id.in_(proposal_ids))
        ).all()
        found = {}
        for proposal, old in rows:
            pending = proposal.status == "pending"
            # Why: une phrase fusionnée ou un souvenir retiré disent plus que la conversation ; eux seuls ne sont
            # lus que de la personne, l'état de la carte l'est de tous.
            theirs = proposal.proposed_to == (reader or "").lower()
            found[proposal.id] = {
                "id": proposal.id,
                "operation": proposal.operation,
                "status": proposal.status,
                "reason": proposal.reason,
                "open": pending and theirs and proposal.conversation_id == conv_id,
                "section": SECTIONS.get(proposal.section) if theirs else None,
                "text": proposal.text if theirs else None,
                "old": old if theirs and pending else None,
                "expires_at": proposal.expires_at if theirs else None,
            }
        return found


def dated(memory: Memory) -> str:
    return f" (jusqu'au {memory.expires_at:%d/%m/%Y})" if memory.expires_at else ""


def show(conv_id: str | None, who: str | None) -> str:
    """La mémoire de la personne qui demande, prête à montrer : par rubrique, avec sa taille, les échus à part."""
    with get_db() as session:
        request = asked(session, conv_id, who)
        found = own(session, request.who)
        current = [memory for memory in found if not over(memory.expires_at)]
        gone = [memory for memory in found if over(memory.expires_at)]
        used = size(current)
        lines = [f"{READ_BY_OTHERS}\n"] if request.read_by_others else []
        lines.append(f"Mémoire : {gauge(used)}")
        if used >= WARNED_FROM:
            lines.append("Attention : la mémoire est pleine ou bientôt pleine, retirer ou raccourcir des souvenirs.")
        for title, listed in [*((label, by_section(current, key)) for key, label in SECTIONS.items()), ("Échus", gone)]:
            if listed:
                lines.append(f"\n**{title}**")
                lines += [
                    f"- n° {m.id} : {m.text}{dated(m)} · modifié le {to_local(m.updated_at):%d/%m/%Y}" for m in listed
                ]
        return "\n".join(lines)


def by_section(found: list[Memory], section: str) -> list[Memory]:
    return [memory for memory in found if memory.section == section]


def for_agent(conv_id: str, who: str) -> str | None:
    """Ce que l'agent reçoit de la mémoire de l'auteur du message, avec ses consignes ; rien hors du site."""
    with get_db() as session:
        conv = session.get(Conversation, conv_id)
        if conv is None or conv.origin == "slack":
            return None
        found = active(session, who.lower())
        listed = "\n".join(f"- [{m.id}] {SECTIONS[m.section]} : {m.text}{dated(m)}" for m in found)
        used = size(found)
    rules = prompt("memory_rules")
    if not found:
        return f"{prompt('memory_empty')}\n\n{rules}"
    return f"{prompt('memory', memories=listed, size=gauge(used))}\n\n{rules}"
