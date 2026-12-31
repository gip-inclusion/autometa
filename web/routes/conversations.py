"""Conversation API routes."""

import asyncio
import json
import logging
import re
import threading
import time
import uuid

from fastapi import APIRouter, Depends, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from sqlalchemy.exc import SQLAlchemyError

from lib import job_mentions, prompts
from lib.tag_suggestions import Subject, build_prompt, parse_response
from lib.taxonomy import build_prompt_taxonomy, load_vocabulary
from web import (
    access,
    access_requests,
    config,
    conversation_actions,
    conversation_html,
    dashboard_context,
    llm,
    sharing,
)
from web.alerts import notify_alert_channel
from web.can import can
from web.concurrency import run_in_thread
from web.conversation_embeddings.query_embedding import embed_query, is_embedding_model_ready
from web.database import page_entries, store
from web.db import get_db
from web.deps import get_current_user, templates
from web.helpers import KNOWLEDGE_ROOT, get_staging_dir, validate_conv_id
from web.publications import drifted_dashboards_for_conversation
from web.redis_conn import DASHBOARDS_CHANNEL
from web.runner import runner
from web.stores.conversations import MEMBER_LINES
from web.stores.turns import FAILED, UNEXPECTED_ERROR
from web.uploads import (
    AVScanFailedError,
    BlockedFileTypeError,
    FileTooLargeError,
    copy_file_for_modification,
    format_file_for_context,
    get_file_content,
)
from web.uploads import (
    upload_file as do_upload_file,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/conversations")

TURN_RUNNING = {"error": "Une réponse est déjà en cours dans cette conversation.", "code": "conversation_running"}


def generate_conversation_title(user_message: str, conv_id: str) -> None:

    def _generate():
        try:
            model = config.OLLAMA_TITLE_MODEL if config.LLM_BACKEND in ("ollama", "cli-ollama") else config.LLM_MODEL
            asked = prompts.prompt("conversation_title", request=user_message[:500])
            title = llm.generate_text(asked, model=model, max_tokens=50).strip()[:100]
            if title:
                store.update_conversation(conv_id, title=title)
        # Why: runs in a background daemon thread for title generation, must not crash.
        except Exception as exc:
            logger.warning("Failed to generate title: %s", exc)

    threading.Thread(target=_generate, daemon=True).start()


def generate_conversation_tags(user_message: str, conv_id: str) -> None:
    """Auto-tag a conversation in a background thread, depuis le vocabulaire synchronise."""

    def _generate():
        try:
            with get_db() as session:
                vocabulary = load_vocabulary(session, include_pending=False)
            if not vocabulary:
                logger.warning("Auto-tag ignore pour %s : vocabulaire vide", conv_id)
                return

            valid = {term.name for terms in vocabulary.values() for term in terms}
            subject = Subject("conversation", conv_id, "", f"Demande : {user_message[:1500]}", [])
            prompt = build_prompt(build_prompt_taxonomy(vocabulary), subject)
            model = config.OLLAMA_TAG_MODEL if config.LLM_BACKEND in ("ollama", "cli-ollama") else config.LLM_MODEL
            response = llm.generate_text(prompt, model=model, max_tokens=120)
            tag_names = parse_response(response, valid)
            if tag_names:
                store.set_conversation_tags(conv_id, tag_names)
                logger.info("Auto-tagged conversation %s: %s", conv_id, tag_names)
        # Why: tourne dans un thread daemon de fond, il ne doit jamais faire tomber le process.
        except Exception as exc:
            logger.warning("Failed to generate tags: %s", exc)

    threading.Thread(target=_generate, daemon=True).start()


@router.post("", dependencies=[can("create", "conversation")])
def create_conversation(user_email: str = Depends(get_current_user)):
    conv = store.create_conversation(user_id=user_email)
    return {
        "id": conv.id,
        "links": {
            "self": f"/api/conversations/{conv.id}",
            "messages": f"/api/conversations/{conv.id}/messages",
            "stream": f"/api/conversations/{conv.id}/stream",
        },
    }


@router.get("", dependencies=[can("list", "conversation")])
def list_conversations(user_email: str = Depends(get_current_user), limit: int = 20):
    convs = store.list_conversations(limit=limit, user_id=user_email)
    return {
        "conversations": [
            {
                "id": c.id,
                "title": c.title,
                "has_report": c.has_report,
                "is_running": c.needs_response,
                "updated_at": c.updated_at.isoformat(),
                "links": {"self": f"/api/conversations/{c.id}"},
            }
            for c in convs
        ]
    }


@router.get("/running", dependencies=[can("list", "conversation")])
def get_running(user_email: str = Depends(get_current_user)):
    return {"running": store.get_running_conversation_ids(user_id=user_email)}


@router.get("/{conv_id}/dashboards", dependencies=[can("write", "conversation")])
def conversation_dashboards(conv_id: str, user_email: str = Depends(get_current_user)):
    conv = store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)
    return {"drifted": drifted_dashboards_for_conversation(conv_id)}


@router.get("/flagged", dependencies=[can("review", "conversation")])
def list_flagged(user_email: str = Depends(get_current_user)):
    convs = store.list_flagged_conversations()
    # Why: `user_id` is a legacy alias for `flagged_by` kept for the deployed
    # /interactive/conversations-echecs/ dashboard. Drop after that consumer
    # migrates to `flagged_by`.
    return {
        "conversations": [
            {
                "id": c.id,
                "title": c.title,
                "flagged_by": c.flag_user_id,
                "user_id": c.flag_user_id,
                "flag_reason": c.flag_reason,
                "flagged_at": c.flagged_at.isoformat() if c.flagged_at else None,
            }
            for c in convs
        ]
    }


def _render_flag_button(request: Request, conv_id: str, user_email: str):
    current_conv = store.get_conversation(conv_id, include_messages=False)
    return templates.TemplateResponse(
        request,
        "_flag_button.html",
        {
            "current_conv": current_conv,
            "user_email": user_email,
            "is_admin": access.is_admin(user_email),
        },
    )


@router.post("/{conv_id}/flag", dependencies=[can("flag", "conversation")])
def flag_conversation(
    conv_id: str,
    request: Request,
    reason: str = Form(default="", max_length=500),
    user_email: str = Depends(get_current_user),
):
    conv = store.get_conversation(conv_id, include_messages=False)
    if conv is None:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)
    if not access.flagger_or_admin(conv, user_email):
        return JSONResponse({"error": "Already flagged by another user"}, status_code=409)
    is_new_flag = conv.flagged_at is None
    store.flag_conversation(conv_id, user_email, reason)
    if is_new_flag:
        title, said = flag_words(conv, reason)
        threading.Thread(
            target=notify_alert_channel,
            # Why: le canal d'alerte n'est pas fait des membres d'une conversation privée : ni son titre ni la raison
            # donnée, qui la raconte, n'y vont.
            args=(_format_flag_notification(conv_id, title, user_email, said),),
            daemon=True,
        ).start()
    return _render_flag_button(request, conv_id, user_email)


def flag_words(conv, reason: str) -> tuple[str | None, str]:
    """Le titre et la raison qu'un signalement donne au canal d'alerte : rien d'une conversation privée."""
    return (access.PRIVATE_TITLE, "") if conv.access == access.RESTRICTED else (conv.title, reason)


def _format_flag_notification(conv_id: str, title: str | None, user_email: str, reason: str) -> str:
    label = title or "Sans titre"
    url = f"{config.BASE_URL}/c/{conv_id}" if config.BASE_URL else conv_id
    message = f":triangular_flag_on_post: *Conversation signalée* par {user_email}\n<{url}|{label}>"
    if reason.strip():
        message += f"\n> {reason.strip()}"
    return message


@router.delete("/{conv_id}/flag", dependencies=[can("unflag", "conversation")])
def delete_flag(conv_id: str, request: Request, user_email: str = Depends(get_current_user)):
    conv = store.get_conversation(conv_id, include_messages=False)
    if conv is None:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)
    store.unflag_conversation(conv_id)
    return _render_flag_button(request, conv_id, user_email)


@router.get("/{conv_id}", dependencies=[can("read", "conversation")])
def get_conversation(conv_id: str, user_email: str = Depends(get_current_user)):
    """Get a conversation with all messages.

    Allows read-only access to any conversation (shared via its link).
    Returns is_owner flag to indicate if current user owns the conversation.
    """
    conv = store.get_conversation(conv_id)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    return {
        **conv.to_dict(),
        "is_running": conv.needs_response,
        "is_owner": access.is_owner(conv, user_email),
        "can_write": access.can_write(conv, user_email),
        "queue": page_entries(conv.pending_messages, "waiting", user_email, conv.user_id),
        "returned": page_entries(conv.pending_messages, "returned", user_email, conv.user_id),
        "others_waiting": store.others_waiting(conv_id, user_email),
        "links": {
            "self": f"/api/conversations/{conv_id}",
            "messages": f"/api/conversations/{conv_id}/messages",
            "stream": f"/api/conversations/{conv_id}/stream",
        },
    }


@router.get("/{conv_id}/turn")
def turn_state(conv_id: str, conv=can("read", "conversation")):
    """Si un tour tourne, quelle est la dernière question et si elle est à reposer : ce qu'une page sans flux demande."""
    conv = conv or store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)
    return {
        "running": conv.needs_response,
        "question": store.last_user_message_id(conv_id),
        "unanswered": store.left_unanswered(conv_id),
    }


@router.get("/{conv_id}/messages/{message_id}/value", dependencies=[can("read", "conversation")])
def message_value(
    conv_id: str,
    message_id: int,
    input_key: str | None = Query(default=None, alias="input"),
    sql: int | None = Query(default=None),
    user_email: str = Depends(get_current_user),
):
    """A value a pill shows cut short, whole: an input of a tool call, the SQL of an API call, else a result's text."""
    message = store.get_message(conv_id, message_id)
    text = message and conversation_actions.value_text(message.content, input_key, sql)
    if text is None:
        return JSONResponse({"error": "Value not found"}, status_code=404)
    return {"text": text}


@router.get("/{conv_id}/similar", dependencies=[can("read", "conversation")])
def similar_conversations(conv_id: str, user_email: str = Depends(get_current_user)):
    """Return similar conversations ordered by proximity to the first user message."""
    conv = store.get_conversation(conv_id)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    first_message = next((msg.content for msg in conv.messages if msg.type == "user"), "")
    if not first_message.strip() or not is_embedding_model_ready():
        return {"conversations": []}

    # Why: une suggestion est une liste ; un admin n'y trouve pas plus les conversations privées des autres que sur la
    # vue des conversations. Filtrer avant de garder les trois plus proches, pas après.
    try:
        vector = embed_query(first_message)
    except OSError, SQLAlchemyError:
        # Why: the model's files are read at each call from a cache that could go away under a running process.
        logger.warning("Query embedding failed", exc_info=True)
        return {"conversations": []}
    readable = access.readable_by(user_email, as_admin=False)
    ids = store.search_conversation_ids_by_embedding(
        vector,
        max_distance=config.SIMILAR_CONVERSATIONS_MAX_DISTANCE,
        exclude_id=conv_id,
        limit=3,
        readable=readable,
    )
    conversations = store.get_conversations_by_ids(ids, readable)
    return {"conversations": [{"id": cid, "title": conversations[cid].title} for cid in ids if cid in conversations]}


@router.delete("/{conv_id}", dependencies=[can("delete", "conversation")])
def delete_conversation(conv_id: str, user_email: str = Depends(get_current_user)):
    conv = store.get_conversation(conv_id)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    if store.delete_conversation(conv_id):
        return Response(status_code=200)
    return JSONResponse({"error": "Failed to delete"}, status_code=500)


@router.post("/{conv_id}/pin", dependencies=[can("pin", "home")])
async def pin_conversation(conv_id: str, request: Request, user_email: str = Depends(get_current_user)):
    conv = store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    body = await request.body()
    data = (await request.json()) if body else {}
    label = data.get("label", "").strip() or conv.title or "Sans titre"

    if store.pin_conversation(conv_id, label):
        return {"ok": True, "label": label}
    return JSONResponse({"error": "Failed to pin"}, status_code=500)


@router.delete("/{conv_id}/pin", dependencies=[can("pin", "home")])
def unpin_conversation(conv_id: str, user_email: str = Depends(get_current_user)):
    if store.unpin_conversation(conv_id):
        return {"ok": True}
    return JSONResponse({"error": "Failed to unpin"}, status_code=500)


@router.patch("/{conv_id}", dependencies=[can("write", "conversation")])
async def update_conversation(conv_id: str, request: Request, user_email: str = Depends(get_current_user)):
    conv = store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    data = await request.json()
    if not data:
        return JSONResponse({"error": "No data provided"}, status_code=400)

    title = data.get("title")
    if title is not None:
        if not isinstance(title, str) or len(title) > 200:
            return JSONResponse({"error": "Le titre doit faire 200 caractères au plus."}, status_code=400)
        store.update_conversation(conv_id, title=title)
        return {"title": title}

    return JSONResponse({"error": "No valid fields to update"}, status_code=400)


def share_view(conv, user_email: str) -> dict:
    """Ce que montrent le bouton de partage et son panneau à cette personne."""
    return {
        "conv": conv,
        "people": sharing.members(conv.id, user_email),
        "is_owner": access.is_owner(conv, user_email),
        "user_email": user_email.lower(),
    }


def share_fragment(request: Request, conv_id: str, user_email: str) -> Response:
    conv = store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)
    return templates.TemplateResponse(request, "_share.html", {"share": share_view(conv, user_email)})


@router.get("/{conv_id}/sharing", dependencies=[can("read", "conversation")])
def conversation_sharing(conv_id: str, request: Request, user_email: str = Depends(get_current_user)):
    """Le bouton de partage et son panneau : le réglage et les membres."""
    return share_fragment(request, conv_id, user_email)


@router.put("/{conv_id}/access", dependencies=[can("share", "conversation")])
async def set_conversation_access(conv_id: str, request: Request, user_email: str = Depends(get_current_user)):
    """Sa propriétaire règle qui lit et qui écrit dans la conversation : l'un des trois réglages."""
    from_panel = request.headers.get("HX-Request") == "true"
    level = (await request.form() if from_panel else await request.json()).get("access")
    if level not in sharing.LEVELS:
        return JSONResponse({"error": "Réglage inconnu"}, status_code=422)
    if not sharing.set_access(conv_id, user_email, level):
        return JSONResponse({"error": "Conversation not found"}, status_code=404)
    await runner.notify(conv_id, "queue")
    return share_fragment(request, conv_id, user_email) if from_panel else {"access": level}


@router.post("/{conv_id}/members", dependencies=[can("invite", "conversation")])
def add_conversation_member(
    conv_id: str, request: Request, email: str = Form(max_length=320), user_email: str = Depends(get_current_user)
):
    """Sa propriétaire ajoute un membre, choisi parmi les personnes connues."""
    try:
        sharing.add_member(conv_id, user_email, email)
    except sharing.UnknownPerson:
        return JSONResponse({"error": "Personne inconnue"}, status_code=422)
    return share_fragment(request, conv_id, user_email)


@router.delete("/{conv_id}/members/{email}", dependencies=[can("uninvite", "conversation")])
async def remove_conversation_member(
    conv_id: str, email: str, request: Request, user_email: str = Depends(get_current_user)
):
    """Sa propriétaire retire un membre."""
    sharing.remove_member(conv_id, user_email, email)
    # Why: le flux d'un tour en cours rejuge alors qui le lit ; celui d'un membre retiré d'une conversation privée s'arrête.
    await runner.notify(conv_id, "queue")
    return share_fragment(request, conv_id, user_email)


@router.delete("/{conv_id}/membership", dependencies=[can("leave", "conversation")])
async def leave_conversation(conv_id: str, user_email: str = Depends(get_current_user)):
    """Un membre se retire lui-même de la conversation."""
    if not sharing.leave(conv_id, user_email):
        return JSONResponse({"error": "Conversation not found"}, status_code=404)
    await runner.notify(conv_id, "queue")
    # Why: qui vient de quitter n'y écrit plus, et ne la lit peut-être plus ; sa page entière est à relire.
    return Response(headers={"HX-Refresh": "true"})


@router.post("/{conv_id}/access-requests", dependencies=[can("request", "conversation")])
async def request_access(conv_id: str, request: Request, user_email: str = Depends(get_current_user)):
    """Qui ne lit pas une conversation demande à y entrer : sa propriétaire est prévenue, sans être nommée."""
    conv = validate_conv_id(conv_id) and store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)
    if access.can_read(conv, user_email):
        return RedirectResponse(f"/c/{conv_id}", status_code=303)
    asked = await access_requests.ask(conv, user_email)
    return templates.TemplateResponse(request, "refused.html", {"conv_id": conv_id, "asked": asked})


@router.post("/{conv_id}/generate-title", dependencies=[can("write", "conversation")])
def generate_title(conv_id: str, user_email: str = Depends(get_current_user)):
    conv = store.get_conversation(conv_id)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    user_messages = []
    last_assistant_msg = None
    for msg in conv.messages:
        if msg.type == "user" and len(user_messages) < 2:
            user_messages.append(msg.content[:300])
        if msg.type == "assistant":
            last_assistant_msg = msg.content[:500]

    # For reports without user messages, use original_query or report title
    if not user_messages and conv.report:
        if conv.report.original_query:
            user_messages.append(conv.report.original_query[:300])
        elif conv.report.title:
            user_messages.append(conv.report.title)

    if not user_messages:
        return JSONResponse({"error": "No user message to generate title from"}, status_code=400)

    context_parts = []
    for i, um in enumerate(user_messages, 1):
        context_parts.append(f"Message utilisateur {i}: {um}")
    if last_assistant_msg:
        context_parts.append(f"Derniere reponse: {last_assistant_msg}")
    context = "\n\n".join(context_parts)

    try:
        model = config.OLLAMA_TITLE_MODEL if config.LLM_BACKEND in ("ollama", "cli-ollama") else config.LLM_MODEL
        asked = prompts.prompt("conversation_title_again", context=context)
        title = llm.generate_text(asked, model=model, max_tokens=50).strip().strip("\"'")[:100]
        store.update_conversation(conv_id, title=title)
        return {"title": title}

    except llm.LLMError as exc:
        logger.error("Failed to generate title: %s", exc)
        return JSONResponse({"error": "Failed to generate title"}, status_code=500)


@router.post("/{conv_id}/fork", dependencies=[can("copy", "conversation")])
def fork_conversation(conv_id: str, user_email: str = Depends(get_current_user)):
    """Fork (deep copy) a conversation.

    Creates a new conversation owned by the current user with all messages copied.
    The original conversation is unchanged.
    """
    source = store.get_conversation(conv_id, include_messages=False)
    if not source:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    new_conv = store.fork_conversation(conv_id, user_email)
    if not new_conv:
        return JSONResponse({"error": "Failed to fork conversation"}, status_code=500)

    return {
        "id": new_conv.id,
        "forked_from": conv_id,
        "links": {
            "self": f"/api/conversations/{new_conv.id}",
            "view": f"/c/{new_conv.id}",
        },
    }


def add_named(conv_id: str, user_email: str, content: str) -> list[dict]:
    """Fait membres les personnes que nomme un message déjà pris ; aucune si la base refuse."""
    try:
        return sharing.add_mentioned(conv_id, user_email, content)
    except SQLAlchemyError as error:
        # Why: le message attend ou son tour est ouvert ; une erreur le rendrait à la saisie, et il partirait deux fois.
        logger.warning("People named in a message of %s not added: %s", conv_id, error)
        return []


def open_dashboard(page: object, author: str) -> str | None:
    """Le tableau de bord que la page dit ouvert à côté de la conversation, s'il existe, à garder sous la question d'`author`."""
    slug = page.get("slug") if isinstance(page, dict) else None
    # Why: une valeur qui n'a pas la forme d'un slug n'est pas donnée à la base, qu'un octet nul ferait échouer.
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9_-]{1,100}", slug):
        return None
    known = store.name_dashboards([slug]).get(slug)
    return dashboard_context.attached(known, page, author) if known else None


@router.post("/{conv_id}/messages", dependencies=[can("write", "conversation")])
async def send_message(conv_id: str, request: Request, user_email: str = Depends(get_current_user)):
    """Send a message to start agent processing.

    Whoever can write in the conversation sends messages; for the others it is read-only.
    """
    conv = store.get_conversation(conv_id)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    data = await request.json()
    if not data or "content" not in data:
        return JSONResponse({"error": "Missing 'content' field"}, status_code=400)

    content = data["content"]
    dashboard = open_dashboard(data.get("dashboard"), user_email)

    # Why: le plafond est celui des messages de la page ; les mentions venues de Slack n'y comptent pas. Les messages
    # d'un groupe, sauf le dernier, passent par le rattrapage, plafonné à 30 000 caractères ; au-delà, le texte de
    # l'utilisateur serait coupé sans qu'il le sache.
    waiting = page_entries(conv.pending_messages, "waiting", user_email, conv.user_id)
    full = sum(len(e["content"]) for e in waiting) + len(content) > 20_000
    queues = conv.conv_type != "knowledge" and not full
    is_first_message = all(msg.type in MEMBER_LINES for msg in conv.messages)
    # Why: un envoi part ou attend, que la page ait su ou non qu'un tour tournait : le serveur seul le sait. Un
    # tour a pu s'ouvrir ou finir entre deux essais, d'où le second passage.
    queue = user_msg = None
    for _ in range(2):
        queue = store.queue_message(conv_id, content, user_email, dashboard) if queues else None
        user_msg = store.start_turn(conv_id, content, user_email, dashboard=dashboard) if queue is None else None
        if queue is not None or user_msg is not None:
            break
    if queue is not None:
        await runner.notify(conv_id, "queue")
        return {
            "status": "queued",
            "queue": queue,
            "added": await run_in_thread(add_named, conv_id, user_email, content),
        }
    if user_msg is None:
        if full and conv.conv_type != "knowledge":
            return JSONResponse(
                {
                    "error": "Trop de messages en attente : attendez la fin de la réponse pour en ajouter.",
                    "code": "queue_full",
                },
                status_code=409,
            )
        return JSONResponse(TURN_RUNNING, status_code=409)
    if conv.origin == "slack":
        # Why: la conversation vient d'être verrouillée pour Slack ; le suivi écarte les mentions qui attendaient.
        await runner.notify(conv_id, "queue")

    if is_first_message:
        generate_conversation_title(content, conv_id)
        generate_conversation_tags(content, conv_id)

    # Session management: generate session_id on first message,
    # reuse on subsequent messages. The CLI resumes the full conversation
    # context (including tool calls/results) from the session file.
    if not conv.session_id:
        store.update_conversation(conv_id, session_id=str(uuid.uuid4()))

    mentions = None
    try:
        added = await run_in_thread(add_named, conv_id, user_email, content)
        # Why: le front n'ouvre le flux qu'au retour de ce POST ; un service de jobs lent ne doit pas le retenir.
        mentions = await asyncio.wait_for(run_in_thread(job_mentions.build_context, content), timeout=5)
    except TimeoutError:
        logger.warning("job mentions context over budget, sent without it")
        mentions = ""
    finally:
        if mentions is None:
            # Why: le tour est déjà réservé ; une erreur imprévue laisserait la conversation bloquée en needs_response.
            # Seul le tour de cette question se clôt : Arrêter puis un renvoi ont pu en ouvrir un autre entre-temps.
            store.close_turn(conv_id, FAILED, note=UNEXPECTED_ERROR, question_id=user_msg.id)
    prompt = dashboard_context.prompt(dashboard, mentions + content)

    # Inject knowledge editing context for knowledge conversations
    if conv.conv_type == "knowledge" and conv.file_path:
        staging_dir = get_staging_dir(conv_id)
        original_path = (KNOWLEDGE_ROOT / conv.file_path).resolve()
        staged_path = (staging_dir / conv.file_path).resolve()

        # Path traversal protection
        if not str(original_path).startswith(str(KNOWLEDGE_ROOT.resolve())) or not str(staged_path).startswith(
            str(staging_dir.resolve())
        ):
            return JSONResponse({"error": "Invalid file path"}, status_code=400)

        if is_first_message:
            if staged_path.exists():
                file_content = staged_path.read_text()
            elif original_path.exists():
                file_content = original_path.read_text()
            else:
                file_content = "(fichier introuvable)"

            knowledge_context = prompts.prompt(
                "knowledge_edit",
                staging_dir=staging_dir,
                file_path=conv.file_path,
                staged_path=staged_path,
                file_content=file_content,
            )
        else:
            knowledge_context = prompts.prompt("knowledge_edit_reminder", staged_path=staged_path)

        prompt = f"{knowledge_context} {prompt}"

    await runner.submit(conv_id, user_msg.id, prompt)

    return {
        "status": "started",
        "after_id": user_msg.id,
        "added": added,
        "links": {
            "stream": f"/api/conversations/{conv_id}/stream",
            "cancel": f"/api/conversations/{conv_id}/cancel",
        },
    }


@router.post("/{conv_id}/relaunch", dependencies=[can("relaunch", "conversation")])
async def relaunch_conversation(conv_id: str, user_email: str = Depends(get_current_user)):
    """Admin-only: relaunch a stuck conversation by re-sending the last user message."""
    conv = store.get_conversation(conv_id)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    # Find the last user message
    last_user_msg = dashboard = None
    for msg in reversed(conv.messages):
        if msg.type == "dashboard_context":
            dashboard = msg.content
        if msg.type == "user":
            last_user_msg = msg
            break
    if not last_user_msg:
        return JSONResponse({"error": "No user message found"}, status_code=400)

    # Why: la dernière question d'une conversation venue de Slack peut être celle d'une autre personne, posée avec
    # son fil ; la rejouer ici la ferait passer pour celle de la propriétaire, sans ce fil.
    if conv.origin == "slack":
        return JSONResponse(
            {"error": "Une conversation venue de Slack ne se relance pas : redemander depuis Slack ou le site."},
            status_code=409,
        )
    # Why: la page a pu être ouverte avant que la question ne reçoive sa réponse, et montrer encore « Relancer ».
    if not store.left_unanswered(conv_id):
        if conv.needs_response:
            return JSONResponse(TURN_RUNNING, status_code=409)
        return JSONResponse(
            {"error": "Cette question n'est plus à relancer : rechargez la page pour voir la suite."}, status_code=409
        )
    # Why: dans une conversation ouverte, la dernière question peut être celle d'une autre personne que la propriétaire.
    author = last_user_msg.author_email or conv.user_id
    claimed = store.restart_turn(conv_id, last_user_msg.id, author)
    if claimed is None:
        return JSONResponse(
            {"error": "La personne qui a posé cette question ne peut plus écrire dans cette conversation."},
            status_code=409,
        )
    if not claimed:
        return JSONResponse(TURN_RUNNING, status_code=409)
    await runner.submit(conv_id, last_user_msg.id, dashboard_context.prompt(dashboard, last_user_msg.content))

    return {"status": "relaunched", "after_id": last_user_msg.id}


def waiting_bubbles(waiting: list[dict]) -> list[dict]:
    """Les messages en attente, chacun avec le HTML de sa bulle."""
    return [{**entry, "html": conversation_html.user_html(entry["content"])} for entry in waiting]


@router.get("/{conv_id}/stream", dependencies=[can("read", "conversation")])
async def stream_conversation(
    conv_id: str,
    after: int = Query(default=0),
    user_email: str = Depends(get_current_user),
):
    """Stream to a page what it lacks of a conversation after message `after`, as HTML, then its running turn."""
    conv = store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    def _sse_event(msg_type: str, data: dict) -> str:
        return f"event: {msg_type}\ndata: {json.dumps(data)}\n\n"

    async def generate():
        fallback_interval = 5
        start = time.monotonic()
        last_fallback = start
        question_id = await asyncio.to_thread(store.last_user_message_id, conv_id)
        live = await asyncio.to_thread(conversation_html.Live, conv_id, after, user_email)

        def look(running: bool) -> list[str]:
            """Les blocs et les pastilles qui ont changé depuis le dernier regard, rendus pour la page."""
            shown = live.look(running)
            if shown is None:
                return []
            blocks = templates.get_template("_conversation_blocks.html").render(blocks=shown["blocks"])
            pill = templates.get_template("_action_pill.html")
            pills = "".join(pill.render(pill=action) for action in shown["pills"])
            return [_sse_event("blocks", {**shown, "blocks": blocks, "pills": pills})]

        # Why: qui écrit reçoit sa file même vide, pour effacer celle d'une page restée ouverte ; qui lit seulement
        # n'en reçoit une que si quelqu'un attend.
        writes = access.can_write(conv, user_email)
        shown_queue: tuple | None = None if writes else ([], [])
        shown_returned: set[str] = set()

        async def queue_changes() -> list[str]:
            """La file et les messages rendus, s'ils ont changé depuis le dernier envoi : la page s'en redessine."""
            nonlocal shown_queue
            pending = await asyncio.to_thread(store.pending_messages, conv_id)
            waiting = page_entries(pending, "waiting", user_email, conv.user_id)
            mine = page_entries(pending, "returned", user_email, conv.user_id)
            if not writes:
                # Why: sans barre de saisie où le remettre, un message rendu serait perdu : il reste affiché, à
                # copier ou à retirer, et la page ne l'acquitte pas.
                waiting, mine = [*mine, *waiting], []
            returned = [e for e in mine if e["id"] not in shown_returned]
            others = await asyncio.to_thread(store.others_waiting, conv_id, user_email)
            chunks = []
            if ([(e["id"], e["status"]) for e in waiting], others) != shown_queue:
                shown_queue = ([(e["id"], e["status"]) for e in waiting], others)
                # Why: une bulle se rend comme une question, ce qui peut prendre du temps : seulement quand la file a
                # changé, et hors de la boucle qui sert les autres requêtes.
                bubbles = await asyncio.to_thread(waiting_bubbles, waiting)
                chunks.append(_sse_event("queue", {"queue": bubbles, "others": others}))
            if returned:
                shown_returned.update(e["id"] for e in returned)
                chunks.append(_sse_event("returned", {"returned": returned}))
            return chunks

        # Why: s'abonner avant de vérifier la fin du tour — un tour fini entre les deux n'enverrait son signal à
        # personne, et le flux ne le verrait qu'au sondage suivant.
        pubsub = await runner.subscribe(conv_id)
        try:
            await pubsub.subscribe(DASHBOARDS_CHANNEL)
            ended = await runner.is_done(conv_id, question_id) or not conv.needs_response
            due = queue_due = True
            looked_at = pace = 0.0
            judged_at, rejudge = time.monotonic(), False
            while True:
                # Why: le droit de lire peut cesser pendant le tour (la conversation devient privée, la personne est
                # retirée). Il est rejugé à chaque signal qui n'est pas une ligne de réponse, et toutes les cinq
                # secondes ; le flux s'arrête alors sans rien rendre de plus.
                if rejudge or time.monotonic() - judged_at >= fallback_interval:
                    judged_at, rejudge = time.monotonic(), False
                    held = await asyncio.to_thread(store.get_conversation, conv_id, False)
                    if not held or not access.can_read(held, user_email):
                        yield _sse_event("refused", {})
                        return
                # Why: une réponse qui s'écrit signale chaque ajout ; la rendre à chacun occuperait le serveur à ne
                # faire que cela. Un regard attend donc son tour, sauf le dernier : la fin du tour se rend aussitôt.
                # Lire les lignes après avoir appris la fin du tour — le runner les écrit avant de la signaler.
                if due and (ended or time.monotonic() - looked_at >= pace):
                    began = time.monotonic()
                    for chunk in await asyncio.to_thread(look, not ended):
                        yield chunk
                    looked_at = time.monotonic()
                    # Why: un long texte se rend lentement ; le pas suit, pour que le rendu reste une part du temps.
                    pace, due = max(config.SSE_RENDER_INTERVAL, 4 * (looked_at - began)), False
                    if queue_due:
                        for chunk in await queue_changes():
                            yield chunk
                    queue_due = False
                    if ended:
                        # Why: seule la personne qui peut écrire se voit proposer de reposer la question ; pas dans une
                        # conversation venue de Slack, qui y perdrait le fil et se fermerait à Slack.
                        retry = (
                            writes and conv.origin != "slack" and await asyncio.to_thread(store.ended_to_retry, conv_id)
                        )
                        yield _sse_event(
                            "done", {"conversation_id": conv_id, "question_id": question_id, "retry": retry}
                        )
                        return
                if time.monotonic() - start >= config.SSE_MAX_SECONDS:
                    yield _sse_event("timeout", {})
                    return

                wait = config.SSE_MESSAGE_WAIT_TIMEOUT
                if due:
                    wait = min(wait, max(pace - (time.monotonic() - looked_at), 0.001))
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=wait)
                if msg and msg["channel"] == DASHBOARDS_CHANNEL:
                    yield _sse_event("dashboard", {"slug": msg["data"]})
                elif msg:
                    due = True
                    # Why: les mises à jour de réponse arrivent par dizaines par tour ; seuls les autres signaux et le
                    # sondage de secours relisent la file.
                    queue_due = queue_due or msg["data"] != "update"
                    rejudge = rejudge or msg["data"] != "update"
                    ended = ended or (
                        msg["data"].startswith("done:") and int(msg["data"].removeprefix("done:")) >= question_id
                    )
                elif not due:
                    yield _sse_event("heartbeat", {})
                    if time.monotonic() - last_fallback >= fallback_interval:
                        last_fallback = time.monotonic()
                        due = queue_due = True
                        ended = await runner.is_done(conv_id, question_id)
        finally:
            await pubsub.unsubscribe()
            await pubsub.aclose()
            await runner.cleanup(conv_id)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/{conv_id}/cancel", dependencies=[can("write", "conversation")])
async def cancel_conversation(conv_id: str, request: Request, user_email: str = Depends(get_current_user)):
    """Arrête le tour en cours ; la page nomme la question du tour qu'elle montrait, pour n'arrêter que celui-là."""
    conv = store.get_conversation(conv_id, include_messages=False)
    if not conv or not conv.needs_response:
        return {"status": "not_running"}
    try:
        # Why: la question arrive d'une page ; sans corps, ou sans elle, c'est le tour en cours qui est arrêté.
        sent = json.loads(await request.body() or b"{}")
        asked = None if sent.get("question") is None else int(sent["question"])
    except ValueError, TypeError, AttributeError:
        return JSONResponse({"error": "La question du tour à arrêter n'est pas lisible."}, status_code=400)
    if not await runner.cancel(conv_id, asked):
        return {"status": "not_running"}
    returned = page_entries(store.pending_messages(conv_id), "returned", user_email, conv.user_id)
    return {"status": "cancelled", "returned": returned}


@router.delete("/{conv_id}/queue/{entry_id}", dependencies=[can("read", "conversation")])
async def take_queued_message(conv_id: str, entry_id: str, user_email: str = Depends(get_current_user)):
    """Retire de la file un message de cette personne et rend son texte, pour la barre de saisie."""
    conv = store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)
    content = store.take_queued(conv_id, entry_id, user_email)
    if content is None:
        return JSONResponse({"error": "Ce message est déjà parti.", "code": "already_sent"}, status_code=409)
    await runner.notify(conv_id, "queue")
    return {"content": content}


@router.post("/{conv_id}/queue/returned/ack", dependencies=[can("read", "conversation")])
async def ack_returned_messages(conv_id: str, request: Request, user_email: str = Depends(get_current_user)):
    """Oublie les messages rendus demandés et donne ceux qui restaient, pour la barre de saisie de cet onglet seul."""
    conv = store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)
    return {"returned": store.ack_returned(conv_id, (await request.json()).get("ids", []), user_email)}


@router.get("/{conv_id}/tags", dependencies=[can("read", "conversation")])
def get_conversation_tags(conv_id: str):
    tags = store.get_conversation_tags(conv_id)
    return {"tags": [{"name": t.name, "type": t.type, "label": t.label} for t in tags]}


@router.put("/{conv_id}/tags", dependencies=[can("write", "conversation")])
async def set_conversation_tags(conv_id: str, request: Request, user_email: str = Depends(get_current_user)):
    conv = store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    data = await request.json()
    if not data or "tags" not in data:
        return JSONResponse({"error": "Missing 'tags' field"}, status_code=400)

    tag_names = data["tags"]
    if not isinstance(tag_names, list):
        return JSONResponse({"error": "'tags' must be a list"}, status_code=400)

    store.set_conversation_tags(conv_id, tag_names)
    tags = store.get_conversation_tags(conv_id)
    return {"tags": [{"name": t.name, "type": t.type, "label": t.label} for t in tags]}


@router.post("/{conv_id}/files", dependencies=[can("write", "conversation")])
async def upload_file_endpoint(conv_id: str, file: UploadFile, user_email: str = Depends(get_current_user)):
    """Upload a file to a conversation.

    Accepts multipart/form-data with 'file' field.
    Returns file metadata and optional text content for small text files.
    """
    conv = store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    # Check conversation type
    if conv.conv_type == "report":
        return JSONResponse({"error": "Cannot upload files to report conversations"}, status_code=400)

    if not file.filename:
        return JSONResponse({"error": "No file selected"}, status_code=400)

    try:
        uploaded_file, text_content = await run_in_thread(
            do_upload_file,
            file_obj=file.file,
            filename=file.filename,
            conversation_id=conv_id,
            user_id=user_email,
            check_duplicate=True,
        )

        response = {
            "file": uploaded_file.to_dict(),
            "text_content": text_content,
            "context_message": format_file_for_context(uploaded_file, text_content),
        }
        return JSONResponse(response, status_code=201)

    except FileTooLargeError as e:
        logger.warning("File too large: %s", e)
        return JSONResponse({"error": "File too large"}, status_code=413)
    except BlockedFileTypeError as e:
        logger.warning("Blocked file type: %s", e)
        return JSONResponse({"error": "File type not allowed"}, status_code=415)
    except AVScanFailedError as e:
        logger.warning("AV scan failed: %s", e)
        return JSONResponse({"error": "File failed security scan"}, status_code=422)
    except OSError as e:
        logger.error("File upload failed: %s", e)
        return JSONResponse({"error": "Upload failed"}, status_code=500)


@router.get("/{conv_id}/files", dependencies=[can("read", "conversation")])
def list_files(conv_id: str):
    conv = store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    files = store.get_conversation_files(conv_id)
    return {"files": [f.to_dict() for f in files]}


@router.get("/{conv_id}/files/{file_id}", dependencies=[can("read", "conversation")])
def get_file(conv_id: str, file_id: int):
    uploaded_file = store.get_uploaded_file(file_id)
    if not uploaded_file:
        return JSONResponse({"error": "File not found"}, status_code=404)

    if uploaded_file.conversation_id != conv_id:
        return JSONResponse({"error": "File not in this conversation"}, status_code=404)

    return {"file": uploaded_file.to_dict()}


@router.get("/{conv_id}/files/{file_id}/content", dependencies=[can("read", "conversation")])
def get_file_content_endpoint(conv_id: str, file_id: int):
    uploaded_file = store.get_uploaded_file(file_id)
    if not uploaded_file:
        return JSONResponse({"error": "File not found"}, status_code=404)

    if uploaded_file.conversation_id != conv_id:
        return JSONResponse({"error": "File not in this conversation"}, status_code=404)

    content = get_file_content(uploaded_file)
    if content is None:
        return JSONResponse({"error": "File content not available"}, status_code=404)

    return Response(
        content=content,
        media_type=uploaded_file.mime_type or "application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{uploaded_file.original_filename}"'},
    )


@router.post("/{conv_id}/files/{file_id}/copy", dependencies=[can("write", "conversation")])
async def copy_file(conv_id: str, file_id: int, request: Request, user_email: str = Depends(get_current_user)):
    """Create a writable copy of an uploaded file for modification.

    Used when the user asks the agent to modify a file.
    The original remains read-only.
    """
    conv = store.get_conversation(conv_id, include_messages=False)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, status_code=404)

    uploaded_file = store.get_uploaded_file(file_id)
    if not uploaded_file:
        return JSONResponse({"error": "File not found"}, status_code=404)

    if uploaded_file.conversation_id != conv_id:
        return JSONResponse({"error": "File not in this conversation"}, status_code=404)

    body = await request.body()
    data = (await request.json()) if body else {}
    new_filename = data.get("filename")

    copy_path = copy_file_for_modification(uploaded_file, new_filename=new_filename)
    if copy_path is None:
        return JSONResponse({"error": "Failed to create copy"}, status_code=500)

    return {
        "copy_path": str(copy_path),
        "original_file": uploaded_file.to_dict(),
    }
