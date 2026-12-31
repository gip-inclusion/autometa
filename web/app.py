"""Autometa web application - FastAPI server with SSE streaming."""

import asyncio
import logging
import mimetypes
import tracemalloc
from contextlib import asynccontextmanager
from pathlib import PurePosixPath
from threading import Event

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.sessions import SessionMiddleware

from lib import failure_detection
from lib.masking.files import prefetch as prefetch_masking_model
from lib.variants import KEY_RE, list_variants
from web.can import Refused, can, refuse, require_rule

from . import config, csp, identity, memory_introspect, origin, slack_listener, sync_to_s3
from . import s3 as s3_module
from .conversation_embeddings.query_embedding import prepare_embedding_model
from .deps import get_current_user, templates
from .helpers import sanitize_for_log
from .log import setup_logging
from .otel import init_otel, instrument_app
from .publications import list_publications
from .redis_conn import close_redis
from .request_context import request_id_middleware
from .runner import runner
from .sentry import init_sentry, set_user_context
from .warmup import run as warmup

# FIXME(vperron): have a logging level config ?
setup_logging(level=logging.DEBUG if config.DEBUG else logging.INFO)
# Silence noisy third-party loggers (boto generates ~30 debug lines per S3 request)
# FIXME(vperron): There were other noisy ones.
for _logger_name in ("botocore", "boto3", "urllib3", "s3transfer", "httpcore", "watchfiles"):
    logging.getLogger(_logger_name).setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# Why: OTel must init before Sentry so SentrySpanProcessor is wired before any span is created.
init_otel()
init_sentry()

if config.MEMORY_PROFILE_DEEP:
    tracemalloc.start(10)


async def _memory_profile_loop():
    while True:
        await asyncio.sleep(config.MEMORY_PROFILE_INTERVAL)
        try:
            # Why: task count must be read on the loop thread; the heap scan (deep) is offloaded
            # so gc.get_objects()/tracemalloc never block request serving on the single worker.
            tasks = len(asyncio.all_tasks())
            await asyncio.to_thread(memory_introspect.log_snapshot, deep=config.MEMORY_PROFILE_DEEP, tasks=tasks)
        except Exception:
            # Why: a profiling glitch must never kill the loop or affect request serving.
            logger.exception("memory profile snapshot failed")


def report_embedding_preparation(task: asyncio.Task) -> None:
    """Log unexpected failures of the optional embedding preparation task."""
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error("Embedding model preparation failed unexpectedly", exc_info=error)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown tasks."""
    # Warmup (cache rebuild) runs in background — app serves requests immediately
    warmup_task = asyncio.create_task(asyncio.to_thread(warmup))
    masking_stop = Event()
    masking_task = asyncio.create_task(asyncio.to_thread(prefetch_masking_model, masking_stop))
    embedding_stop = Event()
    embedding_task = asyncio.create_task(asyncio.to_thread(prepare_embedding_model, embedding_stop))
    embedding_task.add_done_callback(report_embedding_preparation)
    sync_to_s3.start_sync_watcher()

    try:
        failure_detection.ensure_schema()
    except SQLAlchemyError:
        logger.exception(
            "Échec de l'init du schéma dashboard_storage au démarrage — les détections d'erreur ne seront pas journalisées"
        )

    await runner.startup()
    slack_client = slack_listener.start(asyncio.get_running_loop())
    mem_task = asyncio.create_task(_memory_profile_loop()) if config.MEMORY_PROFILE_INTERVAL > 0 else None

    try:
        yield
    finally:
        # Why: cancelling to_thread leaves its worker running, so tell both downloads to stop and join them.
        embedding_stop.set()
        masking_stop.set()
        warmup_task.cancel()
        if mem_task:
            mem_task.cancel()
        await asyncio.gather(embedding_task, masking_task, return_exceptions=True)
        await runner.shutdown()
        try:
            if slack_client:
                await asyncio.to_thread(slack_client.close)
        finally:
            await close_redis()


# Create FastAPI app
# Why: FastAPI pose ses pages de documentation hors des dépendances de l'application ; elles sont
# redéclarées plus bas comme des routes ordinaires, donc derrière la porte.
app = FastAPI(
    lifespan=lifespan,
    dependencies=[Depends(require_rule)],
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
instrument_app(app)
app.add_exception_handler(identity.LoginRequired, identity.refuse)
app.add_exception_handler(Refused, refuse)

# Why: un middleware, pas une dépendance : il couvre aussi les montages et les adresses sans route.
app.middleware("http")(origin.middleware)
app.middleware("http")(request_id_middleware)
app.middleware("http")(csp.csp_middleware)


@app.middleware("http")
async def sentry_user_middleware(request: Request, call_next):
    """Attach the authenticated user to every Sentry event/transaction."""
    set_user_context(identity.email(request))
    return await call_next(request)


# Why: ajouté en dernier, donc le plus à l'extérieur : la session est lue avant tout ce qui en dépend.
# Le préfixe __Host- interdit à un autre site du même domaine de poser ce cookie ; il exige https.
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SESSION_SECRET,
    session_cookie="__Host-autometa" if config.ENV.is_server else "autometa_session",
    max_age=config.SESSION_SECONDS,
    same_site="lax",
    https_only=config.ENV.is_server,
)

app.mount("/static", identity.SessionOnly(StaticFiles(directory="web/static")), name="static")

if config.COMMON_DIR.exists():
    app.mount("/common", identity.SessionOnly(StaticFiles(directory=str(config.COMMON_DIR))), name="common")


@app.get("/openapi.json", include_in_schema=False, dependencies=[can("use", "site")])
def openapi_schema(user_email: str = Depends(get_current_user)):
    return app.openapi()


@app.get("/docs", include_in_schema=False, dependencies=[can("use", "site")])
def swagger_ui(user_email: str = Depends(get_current_user)):
    return get_swagger_ui_html(openapi_url="/openapi.json", title=app.title)


@app.get("/redoc", include_in_schema=False, dependencies=[can("use", "site")])
def redoc(user_email: str = Depends(get_current_user)):
    return get_redoc_html(openapi_url="/openapi.json", title=app.title)


_STATIC_ASSET_EXTS = frozenset({
    ".css",
    ".js",
    ".mjs",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".map",
})


def declared_variants(slug: str) -> list[dict]:
    """Les déclinaisons d'un TDB — vide si la base ne répond pas, pour que la page reste servie."""
    try:
        return list_variants(slug)
    except SQLAlchemyError:
        logger.warning("dashboard_variants injoignable pour %s — index des déclinaisons ignoré", sanitize_for_log(slug))
        return []


@app.get("/interactive/{filename:path}", dependencies=[can("read", "dashboard")])
@app.get("/interactive/", dependencies=[can("read", "dashboard")])
def serve_interactive(request: Request, filename: str = ""):
    if filename.endswith(".py"):
        raise HTTPException(status_code=404)

    if not filename or filename.endswith("/"):
        filename = filename + "index.html"

    if ".." in filename or filename.startswith("/"):
        raise HTTPException(status_code=404)

    # Why: la page servie ne doit jamais énumérer ses déclinaisons — c'est l'application, jamais
    # copiée dans une publication, qui rend l'index quand le lien n'en désigne aucune.
    slug, _, rest = filename.partition("/")
    if rest == "index.html" and "q" not in request.query_params and (declared := declared_variants(slug)):
        production = next((p["url"] for p in list_publications(slug) if p["environment"] == "production"), None)
        return templates.TemplateResponse(
            request,
            "interactive_variants.html",
            {"slug": slug, "variants": declared, "production_url": production},
        )

    if "." not in filename.rsplit("/", 1)[-1] and s3_module.interactive.exists(f"{filename}/index.html"):
        # Why: seul un jeton bien formé suit la redirection — la chaîne de requête n'est jamais
        # recopiée telle quelle.
        token = request.query_params.get("q", "")
        query = f"?q={token}" if KEY_RE.fullmatch(token) else ""
        return RedirectResponse(f"/interactive/{filename}/{query}", status_code=301)

    mime_type, _ = mimetypes.guess_type(filename)
    mime_type = mime_type or "application/octet-stream"
    cache_control = "no-cache" if mime_type == "text/html" else "public, max-age=3600"

    suffix = PurePosixPath(filename).suffix.lower()
    if suffix in _STATIC_ASSET_EXTS and s3_module.interactive.exists(filename):
        url = s3_module.interactive.get_url(filename, expires_in=300)
        if url is not None:
            return RedirectResponse(
                url,
                status_code=307,
                headers={"Cache-Control": "private, max-age=300", "Referrer-Policy": "no-referrer"},
            )

    stream = s3_module.interactive.stream(filename)
    if stream is not None:
        return StreamingResponse(stream, media_type=mime_type, headers={"Cache-Control": cache_control})

    raise HTTPException(status_code=404)


from .benchmark import router as benchmark_router  # noqa: E402
from .routes import (  # noqa: E402
    agents,
    audit,
    auth,
    conversations,
    cron,
    dashboards,
    favorites,
    html,
    jobs,
    knowledge,
    login,
    people,
    query,
    reports,
    sources,
    tag_manager,
)
from .selftest import router as selftest_router  # noqa: E402

app.include_router(selftest_router)
app.include_router(benchmark_router)
app.include_router(query.router)
app.include_router(csp.router)
app.include_router(auth.router)
app.include_router(login.router)
app.include_router(knowledge.router)
app.include_router(reports.api_router)
app.include_router(conversations.router)
app.include_router(favorites.router)
app.include_router(people.router)
app.include_router(tag_manager.router)
# Template-serving routers last (they have catch-all-ish paths)
app.include_router(reports.html_router)
app.include_router(cron.router)
app.include_router(dashboards.router)
app.include_router(sources.router)
app.include_router(jobs.router)
app.include_router(agents.router)
app.include_router(audit.router)
app.include_router(html.router)


def main():
    """Run the development server."""
    print(f"Starting Autometa web server at http://{config.HOST}:{config.PORT}")
    print(f"Agent backend: {config.AGENT_BACKEND}")
    print(f"Working directory: {config.BASE_DIR}")

    uvicorn.run(
        "web.app:app",
        host=config.HOST,
        port=config.PORT,
        reload=config.DEBUG,
        workers=config.WEB_WORKERS,
    )


if __name__ == "__main__":
    main()
