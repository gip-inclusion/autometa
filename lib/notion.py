"""Notion API client — read databases/pages and publish reports."""

import re
import time
from urllib.parse import quote

import httpx

from lib import ascii_text
from web import config

NOTION_TOKEN = config.NOTION_TOKEN
NOTION_REPORTS_DB = config.NOTION_REPORTS_DB
API_VERSION = "2022-06-28"
# Why: depuis 2025-09-03, une base se requête par ses sources de données. create_page, tag_sync et la façade des TDB
# dépendent de l'ancien format : seules les sources de données passent à la nouvelle version.
DATA_SOURCES_VERSION = "2026-03-11"


def is_configured() -> bool:
    return bool(NOTION_TOKEN and NOTION_REPORTS_DB)


class NotionRateLimitError(RuntimeError):
    """Notion still answers 429 after the retries."""


def notion_request(method: str, endpoint: str, payload: dict | None = None, version: str = API_VERSION) -> dict:
    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Notion-Version": version,
        "Content-Type": "application/json",
    }
    url = f"https://api.notion.com/v1/{endpoint}"
    # Why: Notion limite à ~3 req/s ; on retente sur 429 (en respectant Retry-After) avant d'abandonner.
    for _ in range(4):
        resp = httpx.request(method, url, json=payload, headers=headers, timeout=30)
        if resp.status_code != 429:
            resp.raise_for_status()
            return resp.json()
        time.sleep(float(resp.headers.get("Retry-After", 1)))
    raise NotionRateLimitError(f"Notion API rate-limited after retries: {endpoint}")


def db_id_from_url(url: str) -> str:
    """Database/page id from a Notion URL, formatted as a UUID."""
    # Why: l'id (32 hex contigus ou en UUID) est dans le chemin ; le `?v=...`/`#...` est à ignorer.
    path = url.split("?", 1)[0].split("#", 1)[0]
    matches = re.findall(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[0-9a-fA-F]{32}",
        path,
    )
    if not matches:
        raise ValueError(f"No Notion id found in URL: {url}")
    raw = matches[-1].replace("-", "")
    return f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"


def query_rows(
    endpoint: str, filter: dict | None, sorts: list[dict] | None, version: str, limit: int | None = None
) -> list[dict]:
    """Rows of a database or data source query (paginated, all or the first `limit`), optionally filtered and sorted."""
    query = {key: value for key, value in (("filter", filter), ("sorts", sorts)) if value}
    pages = []
    cursor = None
    while True:
        payload = {"page_size": min(limit or 100, 100), **query}
        if cursor:
            payload["start_cursor"] = cursor
        data = notion_request("POST", endpoint, payload, version)
        pages.extend(data["results"])
        if not data.get("has_more") or (limit and len(pages) >= limit):
            break
        cursor = data.get("next_cursor")
    return pages[:limit]


def query_database(
    db_id: str, filter: dict | None = None, sorts: list[dict] | None = None, limit: int | None = None
) -> list[dict]:
    """Rows of a single-source Notion database (paginated, all or the first `limit`), optionally filtered and sorted."""
    return query_rows(f"databases/{db_id}/query", filter, sorts, API_VERSION, limit)


def data_sources(database_id: str) -> list[dict]:
    """The data sources of a database, as {id, name}; none for a linked view whose source is not shared."""
    return notion_request("GET", f"databases/{database_id}", version=DATA_SOURCES_VERSION)["data_sources"]


def query_data_source(data_source_id: str, filter: dict | None = None, sorts: list[dict] | None = None) -> list[dict]:
    """All rows of a data source (paginated), optionally filtered and sorted."""
    return query_rows(f"data_sources/{data_source_id}/query", filter, sorts, DATA_SOURCES_VERSION)


def block_children(block_id: str, version: str = API_VERSION) -> list[dict]:
    """The direct child blocks of a block or page (paginated), without descending."""
    blocks = []
    cursor = None
    while True:
        endpoint = f"blocks/{block_id}/children?page_size=100"
        if cursor:
            endpoint += f"&start_cursor={quote(cursor, safe='')}"
        data = notion_request("GET", endpoint, version=version)
        blocks.extend(data["results"])
        if not data.get("has_more"):
            break
        cursor = data.get("next_cursor")
    return blocks


def get_block_children(block_id: str) -> list[dict]:
    """All child blocks of a block/page, recursing into nested blocks (paginated)."""
    blocks = []
    for block in block_children(block_id):
        blocks.append(block)
        if block.get("has_children"):
            blocks.extend(get_block_children(block["id"]))
    return blocks


BLOCK_PREFIX = {
    "heading_1": "# ",
    "heading_2": "## ",
    "heading_3": "### ",
    "bulleted_list_item": "- ",
    "numbered_list_item": "1. ",
    "toggle": "- ",
    "quote": "> ",
    "callout": "> ",
}


def blocks_markdown(block_id: str, depth: int, indent: str = "") -> list[str]:
    """Markdown lines of a block's children; a sub-page is opened only while depth allows it."""
    lines = []
    for block in block_children(block_id):
        btype = block["type"]
        text = extract_block_text(block)
        if btype == "child_page":
            lines.append(f"\n{indent}## Sous-page : {text}")
            if depth > 1:
                lines += blocks_markdown(block["id"], depth - 1, indent)
            continue
        if btype == "child_database":
            lines.append(f"{indent}(base Notion : {text})")
            continue
        if btype == "code":
            lines.append(f"{indent}```\n{text}\n{indent}```")
        elif btype == "to_do":
            lines.append(f"{indent}- [{'x' if block['to_do'].get('checked') else ' '}] {text}")
        elif text:
            lines.append(f"{indent}{BLOCK_PREFIX.get(btype, '')}{text}")
        if block.get("has_children"):
            lines += blocks_markdown(block["id"], depth, indent + "  ")
    return lines


def page_markdown(page_id: str, depth: int) -> str:
    """A page and its sub-pages down to depth, as Markdown."""
    title = extract_page_title(notion_request("GET", f"pages/{page_id}"))
    return "\n".join([f"# {title}", "", *blocks_markdown(page_id, depth)])


def extract_text_from_rich_text(rich_text_list: list[dict]) -> str:
    return "".join(t.get("plain_text", "") for t in rich_text_list)


def extract_block_text(block: dict) -> str:
    btype = block["type"]
    bdata = block.get(btype, {})
    if "rich_text" in bdata:
        return extract_text_from_rich_text(bdata["rich_text"])
    if "text" in bdata:
        return extract_text_from_rich_text(bdata["text"])
    if btype in ("child_page", "child_database"):
        return bdata.get("title", "")
    return ""


def extract_page_title(page: dict) -> str:
    for val in page["properties"].values():
        if val["type"] == "title":
            return extract_text_from_rich_text(val.get("title", []))
    return ""


def extract_page_properties(page: dict) -> dict:
    props = {}
    for name, val in page["properties"].items():
        ptype = val["type"]
        if ptype == "title":
            props[name] = extract_text_from_rich_text(val.get("title", []))
        elif ptype == "rich_text":
            props[name] = extract_text_from_rich_text(val.get("rich_text", []))
        elif ptype == "select":
            sel = val.get("select")
            props[name] = sel["name"] if sel else None
        elif ptype == "multi_select":
            props[name] = [o["name"] for o in val.get("multi_select", [])]
        elif ptype == "date":
            d = val.get("date")
            props[name] = d["start"] if d else None
        elif ptype == "checkbox":
            props[name] = bool(val.get("checkbox"))
        elif ptype == "relation":
            props[name] = [r["id"] for r in val.get("relation", [])]
        elif ptype == "people":
            props[name] = [p.get("name", p.get("id", "")) for p in val.get("people", [])]
        elif ptype == "status":
            status = val.get("status")
            props[name] = status["name"] if status else None
        elif ptype in ("number", "url", "email", "created_time", "last_edited_time"):
            props[name] = val.get(ptype)
        elif ptype == "unique_id":
            uid = val.get("unique_id") or {}
            props[name] = f"{uid.get('prefix') or ''}{'-' if uid.get('prefix') else ''}{uid.get('number')}"
        elif ptype == "formula":
            f = val.get("formula", {})
            ftype = f.get("type")
            props[name] = f.get(ftype) if ftype else None
        else:
            props[name] = None
    return props


def parse_inline(text: str) -> list[dict]:
    results = []
    pattern = re.compile(
        r"\*\*(.+?)\*\*"  # bold
        r"|\*(.+?)\*"  # italic
        r"|`([^`]+)`"  # inline code
        r"|\[([^\]]+)\]\(([^)]+)\)"  # link
        r"|([^*`\[]+)"  # plain text
        r"|(.)"  # fallback single char
    )
    for m in pattern.finditer(text):
        bold, italic, code, link_text, link_url, plain, fallback = m.groups()
        if bold:
            results.append(rich_text(bold, bold=True))
        elif italic:
            results.append(rich_text(italic, italic=True))
        elif code:
            results.append(rich_text(code, code=True))
        elif link_text:
            results.append(rich_text(link_text, link=link_url))
        elif plain:
            results.append(rich_text(plain))
        elif fallback:
            results.append(rich_text(fallback))
    return results or [rich_text("")]


def rich_text(content: str, bold=False, italic=False, code=False, link=None) -> dict:
    content = content[:2000]
    obj = {
        "type": "text",
        "text": {"content": content},
        "annotations": {
            "bold": bold,
            "italic": italic,
            "code": code,
            "strikethrough": False,
            "underline": False,
            "color": "default",
        },
    }
    if link:
        obj["text"]["link"] = {"url": link}
    return obj


NOTION_CODE_LANG_MAP = {
    "django": "html",
    "bash": "bash",
    "python": "python",
    "javascript": "javascript",
    "html": "html",
    "mermaid": "mermaid",
    "yaml": "yaml",
    "json": "json",
    "css": "css",
    "sql": "sql",
    "shell": "bash",
    "sh": "bash",
}


def markdown_to_blocks(md: str) -> list[dict]:
    # Strip YAML frontmatter
    md = re.sub(r"^---\n.*?\n---\n", "", md, flags=re.DOTALL)

    lines = md.split("\n")
    blocks = []
    i = 0

    while i < len(lines):
        line = lines[i]

        if not line.strip():
            i += 1
            continue

        if re.match(r"^---+\s*$", line):
            blocks.append({"type": "divider", "divider": {}})
            i += 1
            continue

        heading_match = re.match(r"^(#{1,3})\s+(.*)", line)
        if heading_match:
            level = len(heading_match.group(1))
            text = heading_match.group(2).strip()
            htype = f"heading_{level}"
            blocks.append({"type": htype, htype: {"rich_text": parse_inline(text)}})
            i += 1
            continue

        code_match = re.match(r"^```(\w*)", line)
        if code_match:
            lang = code_match.group(1) or "plain text"
            notion_lang = NOTION_CODE_LANG_MAP.get(lang, lang)
            code_lines = []
            i += 1
            while i < len(lines) and not re.match(r"^```\s*$", lines[i]):
                code_lines.append(lines[i])
                i += 1
            i += 1  # skip closing ```
            code_content = "\n".join(code_lines)
            if len(code_content) > 2000:
                code_content = code_content[:1997] + "..."
            blocks.append({
                "type": "code",
                "code": {
                    "rich_text": [rich_text(code_content)],
                    "language": notion_lang,
                },
            })
            continue

        if "|" in line and re.match(r"^\s*\|", line):
            table_lines = []
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                table_lines.append(lines[i])
                i += 1
            data_lines = [line for line in table_lines if not re.match(r"^\s*\|[-:\s|]+\|\s*$", line)]
            if data_lines:
                rows = []
                for tl in data_lines:
                    cells = [c.strip() for c in tl.strip().strip("|").split("|")]
                    rows.append(cells)
                col_count = max(len(r) for r in rows)
                table_rows = []
                for row in rows:
                    while len(row) < col_count:
                        row.append("")
                    row = row[:col_count]
                    table_rows.append({
                        "type": "table_row",
                        "table_row": {
                            "cells": [parse_inline(cell) for cell in row],
                        },
                    })
                blocks.append({
                    "type": "table",
                    "table": {
                        "table_width": col_count,
                        "has_column_header": True,
                        "has_row_header": False,
                        "children": table_rows,
                    },
                })
            continue

        num_match = re.match(r"^(\d+)\.\s+(.*)", line)
        if num_match:
            blocks.append({
                "type": "numbered_list_item",
                "numbered_list_item": {"rich_text": parse_inline(num_match.group(2))},
            })
            i += 1
            continue

        bullet_match = re.match(r"^[-*]\s+(.*)", line)
        if bullet_match:
            blocks.append({
                "type": "bulleted_list_item",
                "bulleted_list_item": {"rich_text": parse_inline(bullet_match.group(1))},
            })
            i += 1
            continue

        para_lines = []
        while (
            i < len(lines) and lines[i].strip() and not re.match(r"^(#{1,3}\s|```|---|\|.*\||\d+\.\s|[-*]\s)", lines[i])
        ):
            para_lines.append(lines[i])
            i += 1
        if para_lines:
            blocks.append({
                "type": "paragraph",
                "paragraph": {"rich_text": parse_inline(" ".join(para_lines))},
            })
            continue

        i += 1

    return blocks


def publish_report(
    title: str,
    content: str,
    website: str | None = None,
    original_query: str | None = None,
    date: str | None = None,
) -> tuple[str, str]:
    """Publish markdown content to Notion. Returns (page_id, url)."""
    if not is_configured():
        raise RuntimeError("Notion not configured (NOTION_TOKEN / NOTION_REPORTS_DB)")

    # Frontmatter is the authoritative source, overrides passed DB fields.
    fm_date = None
    fm_query = None
    m = re.search(r"^date:\s*(\d{4}-\d{2}-\d{2})", content, re.MULTILINE)
    if m:
        fm_date = m.group(1)
    m = re.search(r'^original_query:\s*"?(.+?)"?\s*$', content, re.MULTILINE)
    if m:
        fm_query = m.group(1)

    date = fm_date or date
    original_query = fm_query or original_query

    properties = {
        "Titre": {"title": [{"text": {"content": title}}]},
    }
    if date:
        properties["Date de publication"] = {"date": {"start": date}}
    if website:
        properties["Produits concernés"] = {
            "multi_select": [{"name": website}],
        }
    if original_query:
        properties["Requête initiale"] = {
            "rich_text": [{"text": {"content": original_query[:2000]}}],
        }

    result = notion_request(
        "POST",
        "pages",
        {"parent": {"database_id": NOTION_REPORTS_DB}, "properties": properties},
    )
    append_markdown(result["id"], content)
    return result["id"], result["url"]


def append_markdown(page_id: str, content: str) -> None:
    """Append markdown to a page, in batches of the 100 blocks Notion accepts per call."""
    blocks = markdown_to_blocks(content)
    for i in range(0, len(blocks), 100):
        notion_request("PATCH", f"blocks/{page_id}/children", {"children": blocks[i : i + 100]})


def parent_of(target_id: str) -> tuple[dict, dict]:
    """Where a new page goes under a database or a page, and that database's columns (none under a page)."""
    try:
        return {"database_id": target_id}, notion_request("GET", f"databases/{target_id}")["properties"]
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (400, 404):
            raise
    try:
        notion_request("GET", f"pages/{target_id}")
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(
            f"{target_id} n'est ni une base ni une page partagée avec l'intégration Notion d'Autometa (••• > Connexions)"
        ) from exc
    return {"page_id": target_id}, {}


def column_name(name: str) -> str:
    """A column name as matched: without accents, case or surrounding spaces."""
    return ascii_text.fold(name).casefold().strip()


def property_value(kind: str, value: str | list[str]) -> dict | None:
    """A property of this column type holding a text, names, a link or a date; None for a value the type cannot hold."""
    texts = value if isinstance(value, list) else [value]
    # Why: Notion refuses an option with a comma or over 100 characters, and a link is no choice to add to a list.
    options = [{"name": t} for t in texts if "," not in t and len(t) <= 100 and "://" not in t]
    if kind == "rich_text":
        return {"rich_text": [{"text": {"content": ", ".join(texts)}}]}
    if kind == "url" and re.fullmatch(r"https?://\S+", texts[0]):
        return {"url": texts[0]}
    if kind == "date" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", texts[0]):
        return {"date": {"start": texts[0]}}
    if kind == "multi_select" and options:
        return {"multi_select": options}
    if kind == "select" and len(options) == len(texts) == 1:
        return {"select": options[0]}
    return None


def page_properties(columns: dict, title: str, values: dict[str, str | list[str]]) -> dict:
    """The title, plus each column whose name, matched by column_name, is a key of values and whose type holds it."""
    title_column = next((name for name, prop in columns.items() if prop["type"] == "title"), "title")
    properties = {title_column: {"title": [{"text": {"content": title}}]}}
    for name, prop in columns.items():
        value = values.get(column_name(name))
        if value and (filled := property_value(prop["type"], value)):
            properties[name] = filled
    return properties


def create_page(target_id: str, title: str, values: dict[str, str | list[str]]) -> dict:
    """Create an empty page in a database or under a page; returns its id and url, to be kept before any content."""
    parent, columns = parent_of(target_id)
    properties = page_properties(columns, title, values)
    page = notion_request("POST", "pages", {"parent": parent, "properties": properties})
    return {"id": page["id"], "url": page["url"]}


def parent_id(page_id: str) -> str:
    """The id, formatted as a UUID, of the database or page holding this page."""
    parent = notion_request("GET", f"pages/{page_id}")["parent"]
    return db_id_from_url(parent[parent["type"]])


def replace_page(target_id: str, page_id: str, title: str, content: str, values: dict[str, str | list[str]]) -> dict:
    """Overwrite the title, the matching columns and the whole content of an existing page; returns its id and url."""
    _, columns = parent_of(target_id)
    page = notion_request("PATCH", f"pages/{page_id}", {"properties": page_properties(columns, title, values)})
    replace_content(page_id, content)
    return {"id": page["id"], "url": page["url"]}


def replace_content(page_id: str, content: str) -> None:
    """Replace the whole content of a page with markdown, leaving its properties as they are."""
    for block in get_block_children(page_id):
        if block["parent"].get("page_id") == page_id:
            notion_request("DELETE", f"blocks/{block['id']}")
    append_markdown(page_id, content)
