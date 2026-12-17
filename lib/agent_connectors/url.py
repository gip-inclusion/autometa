"""Preparation url: a public https page or file, as text; Autometa fetches it, never a private address."""

import ipaddress
import re
import socket
from datetime import timedelta
from urllib.parse import urlsplit

import httpx

from web.helpers import now_local

DESCRIPTION = "une page ou un fichier texte public en https (HTML rendu en texte)"
FIELDS = {
    "url": "obligatoire, une adresse https publique ; {date} y devient le jour du run à Paris (AAAA-MM-JJ), "
    "{date:%d-%m-%Y} le même jour en JJ-MM-AAAA, {date-1} la veille"
}
TEXT_TYPES = ("text/", "application/json", "application/xml")
# Why: only digits and unreserved separators can come out of it, so the date needs no URL encoding and can
# neither open a path segment nor a parameter.
DATE = re.compile(r"\{date(?:-(\d{1,3}))?(?::(%[dmY](?:[-_.]?%[dmY])*))?\}")
# Why: a misspelt template would be sent as it is and fail at the run; any other brace stays literal.
DATE_ATTEMPT = re.compile(r"\{\s*date\b[^}]*\}?", re.IGNORECASE)


def errors(step: dict) -> list[str]:
    url = step.get("url")
    parts = urlsplit(url) if isinstance(url, str) else None
    if not (parts and len(url) <= 2000 and parts.scheme == "https" and parts.hostname and "@" not in parts.netloc):
        return ["url : attendu une adresse https:// sans identifiants."]
    if DATE_ATTEMPT.search(parts.netloc):
        return ["url : la date se place après le nom du site, jamais dedans."]
    return [
        f"url : gabarit de date {found!r} invalide, attendu {{date}}, {{date-1}} (la veille) ou {{date:%d-%m-%Y}}, "
        "avec %d, %m et %Y, séparés au plus par un tiret, un point ou un soulignement."
        for found in DATE_ATTEMPT.findall(url)
        if not DATE.fullmatch(found)
    ]


def source(step: dict) -> str:
    return step["url"]


def dated(url: str) -> str:
    """The address with each date template replaced by the day of the run in Paris, or days before it."""
    today = now_local()
    return DATE.sub(lambda m: f"{today - timedelta(days=int(m[1] or 0)):{m[2] or '%Y-%m-%d'}}", url)


def public_address(host: str) -> str | None:
    """The address to connect to, only when every address of the host is public; None otherwise."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return None
    addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    return str(addresses[0]) if addresses and all(a.is_global for a in addresses) else None


def pinned(url: str, address: str) -> str:
    parts = urlsplit(url)
    netloc = f"[{address}]" if ":" in address else address
    return parts._replace(netloc=netloc + (f":{parts.port}" if parts.port else "")).geturl()


def html_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6]|section|article)>", "\n", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    return "\n".join(line for line in (re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()) if line)


def client() -> httpx.Client:
    return httpx.Client(timeout=30, follow_redirects=False)


def read(url: str, address: str, limit: int) -> tuple[str, str]:
    """The text of a public page, read from the checked address, refused beyond limit bytes."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    with client() as session:
        # Why: the connection goes to the address checked, never to a second resolution of the name (DNS
        # rebinding); Host and SNI keep the name, so the certificate is still verified against it.
        request = session.build_request(
            "GET",
            pinned(url, address),
            headers={"Host": host + (f":{parts.port}" if parts.port else "")},
            extensions={"sni_hostname": host},
        )
        resp = session.send(request, stream=True)
        try:
            resp.raise_for_status()
            kind = resp.headers.get("content-type", "")
            if not kind.startswith(TEXT_TYPES):
                raise ValueError(f"préparation url {host} : contenu {kind or 'inconnu'}, seul le texte est lu")
            too_big = ValueError(f"préparation url {host} : réponse de plus de {limit} octets, rien n'est lu")
            if int(resp.headers.get("content-length") or 0) > limit:
                raise too_big
            body = bytearray()
            for chunk in resp.iter_bytes():
                body += chunk
                if len(body) > limit:
                    raise too_big
        finally:
            resp.close()
    return kind, body.decode(resp.encoding or "utf-8", errors="replace")


def prepare(step: dict, cap: int, cursor: int) -> dict:
    url = dated(step["url"])
    host = urlsplit(url).hostname or ""
    if not (address := public_address(host)):
        raise ValueError(f"préparation url : {host} ne résout pas vers une adresse publique, le run n'est pas lancé")
    # Why: HTML weighs up to about ten times its text; beyond that, the page cannot fit the cap anyway.
    limit = 10 * cap
    try:
        kind, text = read(url, address, limit)
    except httpx.HTTPError as exc:
        raise ValueError(f"préparation url {host} : lecture impossible ({exc})") from exc
    return {"source": url, "content": html_text(text) if "html" in kind else text}
