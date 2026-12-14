"""Client Brevo en lecture seule : modèles, campagnes et volumes d'envoi, jamais les contacts."""

import logging
import time
from collections import defaultdict
from typing import Any, Iterator, Optional

import httpx

from lib.api_signals import emit_api_signal
from lib.pii import EMAIL
from lib.source_request import InvalidRequest, check_request
from lib.sources import get_default_instance, get_source_config, list_instances

logger = logging.getLogger(__name__)

# Why: aucune route de contacts ou de listes n'est appelée, chaque réponse est réduite à une liste blanche de
# champs, et les événements d'envoi, qui portent l'adresse du destinataire, ne sortent qu'agrégés par modèle.
BASE_URL = "https://api.brevo.com/v3"
DEFAULT_TIMEOUT = 30
EVENT_PAGE = 5000
# Garde-fous anti-emballement : 20 pages de chaque route, soit 100 000 événements d'envoi au plus.
MAX_PAGES = 20
MAX_DAYS = 90  # limite de l'API Brevo pour les événements


class BrevoError(Exception):
    """Erreur d'appel à l'API Brevo."""


class BrevoInvalidRequest(BrevoError, InvalidRequest):
    """Requête refusée avant l'appel : méthode, paramètre ou valeur inconnus."""


def template(t: dict, with_content: bool) -> dict:
    out = {
        "id": t.get("id"),
        "name": masked(t.get("name")),
        "subject": masked(t.get("subject")),
        "isActive": t.get("isActive"),
        "tag": masked(t.get("tag")),
        "sender": masked((t.get("sender") or {}).get("name")),
        "createdAt": t.get("createdAt"),
        "modifiedAt": t.get("modifiedAt"),
    }
    if with_content:
        out["htmlContent"] = masked(t.get("htmlContent"))
    return out


def masked(text: Optional[str]) -> Optional[str]:
    return EMAIL.sub("[adresse masquée]", text) if isinstance(text, str) else text


def campaign(c: dict, with_content: bool) -> dict:
    stats = (c.get("statistics") or {}).get("globalStats") or {}
    out = {
        "id": c.get("id"),
        "name": masked(c.get("name")),
        "subject": masked(c.get("subject")),
        "previewText": masked(c.get("previewText")),
        "status": c.get("status"),
        "type": c.get("type"),
        "tag": masked(c.get("tag")),
        "sender": masked((c.get("sender") or {}).get("name")),
        "listIds": (c.get("recipients") or {}).get("lists") or [],
        "createdAt": c.get("createdAt"),
        "scheduledAt": c.get("scheduledAt"),
        "sentDate": c.get("sentDate"),
        "stats": {
            k: stats[k]
            for k in (
                "sent",
                "delivered",
                "uniqueViews",
                "uniqueClicks",
                "unsubscriptions",
                "hardBounces",
                "softBounces",
                "opensRate",
            )
            if k in stats
        },
    }
    if with_content:
        out["htmlContent"] = masked(c.get("htmlContent"))
    return out


def capped_days(days: int) -> int:
    if not isinstance(days, int) or isinstance(days, bool):
        raise BrevoInvalidRequest(f"days doit être un entier, reçu {days!r}")
    return max(1, min(days, MAX_DAYS))


class BrevoClient:
    def __init__(self, instance: Optional[str] = None, api_key: Optional[str] = None, timeout: int = DEFAULT_TIMEOUT):
        self.instance = instance or get_default_instance("brevo")
        accounts = list_instances("brevo")
        if self.instance not in accounts:
            raise BrevoInvalidRequest(f"compte Brevo inconnu : {self.instance!r}. Comptes : {', '.join(accounts)}")
        if api_key is None:
            try:
                api_key = get_source_config("brevo", self.instance).get("api_key")
            except ValueError as e:
                raise BrevoError(f"Brevo {self.instance} : {e}") from e
        if not api_key:
            raise BrevoError(f"Brevo {self.instance} : clé absente")
        self.timeout = timeout
        self._session = httpx.Client(
            base_url=BASE_URL,
            headers={"api-key": api_key, "accept": "application/json"},
            transport=httpx.HTTPTransport(retries=2),
            timeout=httpx.Timeout(timeout, connect=10),
        )

    def close(self) -> None:
        self._session.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _get(self, path: str, params: Optional[dict] = None) -> Any:
        try:
            resp = self._session.get(path, params=params)
            resp.raise_for_status()
            data = resp.json() if resp.content else {}
        except httpx.HTTPStatusError as e:
            # Why: le corps distingue un 401 « unrecognised IP » d'une clé révoquée ; tronqué, il reste lisible.
            body = masked(e.response.text)[:200]
            raise BrevoError(f"Brevo {self.instance} GET {path} -> HTTP {e.response.status_code} {body}") from e
        except httpx.RequestError as e:
            raise BrevoError(f"Brevo {self.instance} GET {path} -> {e}") from e
        except ValueError as e:
            raise BrevoError(f"Brevo {self.instance} GET {path} -> réponse qui n'est pas du JSON") from e
        emit_api_signal(source="brevo", instance=self.instance, url=f"{BASE_URL}{path}", method=f"GET {path}")
        return data

    def pages(self, path: str, key: str, size: int, params: dict) -> Iterator[list[dict]]:
        """Pages successives d'une route, jusqu'à une page incomplète ou au plafond de MAX_PAGES."""
        for page in range(MAX_PAGES):
            batch = self._get(path, {**params, "limit": size, "offset": page * size}).get(key) or []
            yield batch
            if len(batch) < size:
                return
        logger.warning("brevo.pagination_cap", extra={"brevo.path": path})

    def list_templates(self, with_content: bool = False) -> list[dict]:
        """Modèles d'email transactionnels du compte, actifs ou non."""
        return [
            template(t, with_content) for batch in self.pages("/smtp/templates", "templates", 1000, {}) for t in batch
        ]

    def list_campaigns(self, status: Optional[str] = None, with_content: bool = False) -> list[dict]:
        """Campagnes du compte, les plus récentes d'abord, avec leurs statistiques globales."""
        params: dict[str, Any] = {
            "sort": "desc",
            "statistics": "globalStats",
            "excludeHtmlContent": "false" if with_content else "true",
        }
        if status:
            params["status"] = status
        return [
            campaign(c, with_content)
            for batch in self.pages("/emailCampaigns", "campaigns", 100, params)
            for c in batch
        ]

    def sends_by_template(self, days: int = 30) -> dict:
        """Demandes d'envoi par modèle sur les derniers jours. Ni adresse ni objet rendu d'un destinataire ne sort."""
        days = capped_days(days)
        counts: dict = defaultdict(lambda: {"count": 0, "lastDate": None})
        # Why: jusqu'à MAX_PAGES appels ; le délai du client borne toute la méthode, pas chaque page.
        deadline = time.monotonic() + self.timeout
        truncated = False
        params = {"event": "requests", "days": days, "sort": "desc"}
        for batch in self.pages("/smtp/statistics/events", "events", EVENT_PAGE, params):
            for e in batch:
                # Why: l'objet rendu d'un modèle peut porter une donnée du destinataire ; on ne garde que son
                # identifiant, et l'objet du modèle se lit par `templates`. Un email sans modèle n'a que son objet.
                tid = e.get("templateId")
                row = counts[(tid, None) if tid is not None else (None, e.get("subject"))]
                row["count"] += 1
                # Tri décroissant : le premier événement vu est le plus récent.
                row["lastDate"] = row["lastDate"] or e.get("date")
            truncated = len(batch) == EVENT_PAGE
            if truncated and time.monotonic() > deadline:
                break
        if truncated:
            logger.warning("brevo.events_cap", extra={"brevo.instance": self.instance, "brevo.days": days})
        templates, rare = [], {"templateId": None, "count": 0, "subject": None, "lastDate": None, "subjects": 0}
        for (tid, subject), row in counts.items():
            if tid is not None:
                templates.append({"templateId": tid, **row})
            # Why: un objet vu moins de 5 fois est personnalisé (nom de structure, parfois de personne) ; il
            # rejoint une ligne sans objet pour que la sortie ne cite personne. Un email sans objet la rejoint
            # aussi, sinon deux lignes sans modèle ni objet se suivraient.
            elif subject and row["count"] >= 5 and not EMAIL.search(subject):
                templates.append({
                    "templateId": None,
                    "count": row["count"],
                    "subject": subject,
                    "lastDate": row["lastDate"],
                })
            else:
                rare["count"] += row["count"]
                rare["subjects"] += 1
                rare["lastDate"] = max(filter(None, (rare["lastDate"], row["lastDate"])), default=None)
        if rare["count"]:
            templates.append(rare)
        templates.sort(key=lambda r: -r["count"])
        return {"days": days, "truncated": truncated, "templates": templates}


METHODS = {
    "templates": ("list_templates", {"with_content"}),
    "campaigns": ("list_campaigns", {"status", "with_content"}),
    "sends_by_template": ("sends_by_template", {"days"}),
}


def run(instance: str, method: str, params: Optional[dict] = None, timeout: int = DEFAULT_TIMEOUT) -> Any:
    """Point d'entrée commun de la façade et de /api/query : une méthode permise, des paramètres permis."""
    params = check_request(
        "Brevo", {m: (set(), allowed) for m, (_, allowed) in METHODS.items()}, method, params, BrevoInvalidRequest
    )
    if not isinstance(params.get("with_content", False), bool):
        raise BrevoInvalidRequest(f"with_content doit être un booléen, reçu {params['with_content']!r}")
    if not isinstance(params.get("status", ""), str):
        raise BrevoInvalidRequest(f"status doit être une chaîne, reçu {params['status']!r}")
    with BrevoClient(instance, timeout=timeout) as client:
        return getattr(client, METHODS[method][0])(**params)
