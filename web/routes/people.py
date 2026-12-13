"""Les personnes connues d'Autometa, cherchées par nom pour en faire des membres d'une conversation."""

from fastapi import APIRouter, Depends, Query

from web import sharing
from web.can import can
from web.deps import get_current_user

router = APIRouter(prefix="/api/users")


@router.get("", dependencies=[can("search", "user")])
def search_users(q: str = Query(default="", max_length=100), user_email: str = Depends(get_current_user)):
    """Les personnes dont le nom ou l'adresse commence par `q`, sans celle qui cherche."""
    return {"users": sharing.search(q, user_email)}
