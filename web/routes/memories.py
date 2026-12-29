"""La décision d'une personne sur un changement de mémoire que l'agent lui propose."""

import logging
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import SQLAlchemyError

from web import memories
from web.can import can
from web.conversation_html import memory_card
from web.deps import get_current_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/memories", tags=["memories"])


@router.post("/proposals/{proposal_id}/{decision}", dependencies=[can("decide", "memory")])
def decide_proposal(
    proposal_id: int, decision: Literal["keep", "ignore"], user_email: str = Depends(get_current_user)
) -> HTMLResponse:
    """Garde ou ignore la proposition, et rend sa carte dans son nouvel état."""
    try:
        conv_id = memories.decide(proposal_id, user_email, decision == "keep")
        shown = memories.cards(conv_id, [proposal_id], user_email)
    except LookupError:
        return HTMLResponse("Cette proposition n'existe plus.", status_code=404)
    except PermissionError:
        return HTMLResponse("Cette proposition est faite à une autre personne.", status_code=403)
    except SQLAlchemyError as error:
        # Why: le texte de l'erreur cite le souvenir.
        logger.error("Décision sur une proposition de mémoire non enregistrée : %s", type(error).__name__)
        return HTMLResponse("La mémoire est indisponible, réessayez dans un instant.", status_code=503)
    return HTMLResponse(memory_card(shown.get(proposal_id)))
