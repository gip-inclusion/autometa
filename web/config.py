"""Configuration for the Autometa web application."""

import os
import secrets
from pathlib import Path

import sentry_sdk
from dotenv import load_dotenv

from web.environment import Environment

# Base directory (Autometa project root)
BASE_DIR = Path(__file__).parent.parent.resolve()

load_dotenv(BASE_DIR / ".env")

# Data directory - can be overridden for local development with remote data
# Default: ./data (relative to BASE_DIR)
DATA_DIR = Path(os.getenv("DATA_DIR", BASE_DIR / "data")).resolve()

# Agent backend: "cli", "cli-ollama", "cli-mistral", or "fake" (scripted turns for the local browser suite only)
AGENT_BACKEND = os.getenv("AGENT_BACKEND", "cli").lower()

# Moteur de secours quand la limite d'usage du moteur principal est atteinte. Vide = désactivé.
AGENT_FALLBACK_BACKEND = os.getenv("AGENT_FALLBACK_BACKEND", "").strip().lower()

# LLM backend for short prompts (titles, tags). Defaults to AGENT_BACKEND.
LLM_BACKEND = os.getenv("LLM_BACKEND", "").strip().lower() or AGENT_BACKEND

# Claude CLI path (uses system default if not set)
CLAUDE_CLI = os.getenv("CLAUDE_CLI", "claude")

# Retries quand le CLI échoue sur une erreur transitoire de l'API Anthropic (5xx / overloaded).
CLI_TRANSIENT_MAX_RETRIES = int(os.getenv("AUTOMETA_CLI_TRANSIENT_MAX_RETRIES", "2"))

# Part de la fenêtre du modèle (en %) au-delà de laquelle le moteur principal repart d'un résumé ; 0 = seuil du CLI.
CONTEXT_RELAY_PCT = int(os.getenv("CONTEXT_RELAY_PCT") or 0)

# Modèle pour les short prompts (titres, tags) — appelé par web.llm_call.
LLM_MODEL = os.getenv("LLM_MODEL", "claude-haiku-4-5")

# Allowed tools for the agent (CLI backend only - SDK ignores this)
# Bash patterns use glob wildcards (* matches anything)
# NOTE: Real security boundary is the container, not LLM tool restrictions
ALLOWED_TOOLS = os.getenv(
    "ALLOWED_TOOLS",
    "Read,Write,Edit,Glob,Grep,WebFetch,"
    "Bash(curl:*inclusion.gouv.fr*),Bash(curl:*inclusion.beta.gouv.fr*),"
    "Bash(curl:*github.com/gip-inclusion*),Bash(curl:*github.com/betagouv*),"
    "Bash(curl:*raw.githubusercontent.com/gip-inclusion*),Bash(curl:*raw.githubusercontent.com/betagouv*),"
    "Bash(curl:*api.github.com*),"
    "Bash(jq:*),"
    "Bash(python:*),Bash(python3:*),"
    "Bash(.venv/bin/python:*)",
)

# Outils toujours bloqués (même sous --dangerously-skip-permissions). AskUserQuestion ne s'affiche pas dans notre UI.
DISALLOWED_TOOLS = os.getenv("DISALLOWED_TOOLS", "AskUserQuestion")

# Ollama (moteur de secours). qwen3-coder-next a été retiré le 2026-07-15.
OLLAMA_REMOTE_BASE_URL = os.getenv("OLLAMA_REMOTE_BASE_URL", "https://ollama.com")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "glm-5.2")
OLLAMA_API_KEY = os.getenv("OLLAMA_API_KEY", "")
# Why: sortir du réseau vers un tiers doit être un acte explicite, jamais un défaut hérité — une
# instance locale ignore le jeton, Ollama Cloud l'exige, donc sa présence est le choix de cible.
OLLAMA_BASE_URL = OLLAMA_REMOTE_BASE_URL if OLLAMA_API_KEY else os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
# Modèle que le CLI donne à ses sous-agents et tâches de fond, là où il appellerait Haiku : un petit
# modèle, pour ne pas faire tourner le gros modèle de secours dans chaque sous-agent.
OLLAMA_SMALL_MODEL = os.getenv("OLLAMA_SMALL_MODEL", "gemma4:31b-cloud")
OLLAMA_TITLE_MODEL = os.getenv("OLLAMA_TITLE_MODEL", OLLAMA_MODEL)
OLLAMA_TAG_MODEL = os.getenv("OLLAMA_TAG_MODEL", OLLAMA_MODEL)
OLLAMA_REQUEST_TIMEOUT = float(os.getenv("OLLAMA_REQUEST_TIMEOUT", "120"))

# Mistral (AGENT_BACKEND=cli-mistral) : la clé envoie les conversations à l'API de Mistral, un tiers.
MISTRAL_API_KEY = os.getenv("MISTRAL_API_KEY", "")
MISTRAL_BASE_URL = os.getenv("MISTRAL_BASE_URL", "https://api.mistral.ai").rstrip("/")
MISTRAL_MODEL = os.getenv("MISTRAL_MODEL", "mistral-5-flash")
# Fenêtre du modèle, d'après https://docs.mistral.ai/models/mistral-5-flash : le CLI y rapporte son seuil de compaction.
MISTRAL_CONTEXT_TOKENS = int(os.getenv("MISTRAL_CONTEXT_TOKENS") or 1_000_000)

# Backend capability helpers
USES_CLAUDE_CLI = AGENT_BACKEND == "cli" or LLM_BACKEND == "cli"

# Display timezone (IANA name, e.g. "Europe/Paris")
DISPLAY_TIMEZONE = os.getenv("DISPLAY_TIMEZONE", "Europe/Paris")

# Web server settings
HOST = os.getenv("WEB_HOST", "127.0.0.1")
PORT = int(os.getenv("WEB_PORT", "5000"))
DEBUG = os.getenv("WEB_DEBUG", "false").lower() == "true"

# Base URL for generating absolute links
# Only needed when sharing links outside the app; prefer relative URLs otherwise.
BASE_URL = os.getenv("BASE_URL", "").rstrip("/")

# Adresse publique de l'application de prod : liens vers ses conversations produits depuis un poste local.
PROD_URL = os.getenv("PROD_URL", "https://autometa.inclusion.gouv.fr").rstrip("/")

# Default user for local development (when oauth-proxy not present)
DEFAULT_USER = os.getenv("DEFAULT_USER", "admin@localhost")

# Admin users who can see all conversations (comma-separated emails)
ADMIN_USERS = [
    email.strip().lower()
    for email in os.getenv("ADMIN_USERS", "louisjean.teitelbaum@inclusion.gouv.fr").split(",")
    if email.strip()
]

# Qui établit l'identité d'une requête : "proxy" (oauth2-proxy devant l'application, en-tête X-Forwarded-Email)
# ou "app" (connexion OIDC par l'application, session). bin/with_review_app_auth.sh lit la même variable.
# Why: lue telle quelle, comme par le script de démarrage : une casse ou un espace de trop arrête le démarrage.
AUTH_MODE = os.getenv("AUTH_MODE") or "proxy"
if AUTH_MODE not in ("proxy", "app"):
    raise ValueError(f"AUTH_MODE vaut « {AUTH_MODE} » : seuls « proxy » et « app » sont admis.")

# Why: les réglages de connexion sont ceux d'oauth2-proxy, sous leurs noms : passer d'un mode à l'autre
# ne demande ni de les recopier ni de les tenir en double.
OIDC_ISSUER_URL = os.getenv("OAUTH2_PROXY_OIDC_ISSUER_URL", "")
OIDC_CLIENT_ID = os.getenv("OAUTH2_PROXY_CLIENT_ID", "")
OIDC_CLIENT_SECRET = os.getenv("OAUTH2_PROXY_CLIENT_SECRET", "")
# Why: derrière le routeur l'application se voit en http ; l'adresse de retour ne se déduit pas de la requête.
OIDC_REDIRECT_URL = os.getenv("OAUTH2_PROXY_REDIRECT_URL", "")

# Signe le cookie de session. Why: propre à l'application, jamais le secret du cookie du proxy.
SESSION_SECRET = os.getenv("SESSION_SECRET", "")
# Why: un jour, sans prolongation : une personne retirée du fournisseur d'identité n'entre plus le lendemain
# au plus tard. Chaque jour de plus repasse par lui.
SESSION_SECONDS = int(os.getenv("SESSION_SECONDS") or 24 * 3600)
if AUTH_MODE == "app":
    absent = [
        name
        for name, value in {
            "OAUTH2_PROXY_OIDC_ISSUER_URL": OIDC_ISSUER_URL,
            "OAUTH2_PROXY_CLIENT_ID": OIDC_CLIENT_ID,
            "OAUTH2_PROXY_CLIENT_SECRET": OIDC_CLIENT_SECRET,
            "OAUTH2_PROXY_REDIRECT_URL": OIDC_REDIRECT_URL,
        }.items()
        if not value
    ]
    if absent or len(SESSION_SECRET) < 32:
        raise ValueError(
            f"AUTH_MODE=app demande {', '.join(absent) or 'ses réglages'} et un SESSION_SECRET d'au moins 32 caractères."
        )
# Why: hors du mode app personne n'ouvre de session ; un secret tiré au démarrage suffit à monter le middleware.
SESSION_SECRET = SESSION_SECRET or secrets.token_urlsafe(32)

# Database: PostgreSQL via DATABASE_URL (required)
DATABASE_URL = (os.getenv("DATABASE_URL") or "").replace("postgres://", "postgresql://")
# Connections each process that opens the database keeps open (web, crons, the agent's scripts), and how many more it
# may open under load; in the web process, pages, the turns being played and the dashboards share them. Their sum,
# times the processes, stays under the database plan's connection limit (30 on Starter 512M, 120 on Starter 2G).
DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE") or 2)
DB_MAX_OVERFLOW = int(os.getenv("DB_MAX_OVERFLOW") or 3)

SSE_MESSAGE_WAIT_TIMEOUT = float(os.getenv("AUTOMETA_SSE_MESSAGE_WAIT_TIMEOUT", "3"))
SSE_MAX_SECONDS = float(os.getenv("AUTOMETA_SSE_MAX_SECONDS", "300"))
# Le temps que le flux d'une conversation laisse au moins entre deux rendus du tour en cours.
SSE_RENDER_INTERVAL = float(os.getenv("AUTOMETA_SSE_RENDER_INTERVAL", "0.2"))

# Agent-produced scripts directory
SCRIPTS_DIR = DATA_DIR / "scripts"

# Interactive files directory (agent-generated exports, dashboards)
# Used for local storage fallback when S3 is not configured
INTERACTIVE_DIR = DATA_DIR / "interactive"

# System cron tasks (checked into repo, always available)
CRON_DIR = BASE_DIR / "cron"

# Common shared assets (CSS/JS frameworks used by interactive apps)
# Always relative to BASE_DIR (framework code, not per-environment data)
COMMON_DIR = BASE_DIR / "data" / "common"

# Uploads directory for user-uploaded files in chat
UPLOADS_DIR = DATA_DIR / "uploads"

# Modified files directory (writable copies of uploaded files for agent modifications)
MODIFIED_DIR = DATA_DIR / "modified"

# File upload limits
MAX_UPLOAD_SIZE = int(os.getenv("MAX_UPLOAD_SIZE", 200 * 1024 * 1024))  # 200 MB default
# Text file size threshold for including content directly in conversation
TEXT_FILE_INLINE_LIMIT = int(os.getenv("TEXT_FILE_INLINE_LIMIT", 50 * 1024))  # 50 KB default

S3_BUCKET = os.getenv("S3_BUCKET")
S3_ENDPOINT = os.getenv("S3_ENDPOINT")
S3_ACCESS_KEY = os.getenv("S3_ACCESS_KEY")
S3_SECRET_KEY = os.getenv("S3_SECRET_KEY")
S3_REGION = os.getenv("S3_REGION", "fr-par")
BACKUP_S3_BUCKET = os.getenv("BACKUP_S3_BUCKET")
# Why: sans cette variable, le balayeur du bucket ne fait que lister ce qu'il effacerait.
S3_JANITOR_DELETE = os.getenv("S3_JANITOR_DELETE", "false").lower() == "true"
PUBLIC_S3_BUCKET_STAGING = os.getenv("PUBLIC_DASHBOARDS_BUCKET_STAGING")
PUBLIC_S3_BUCKET_PROD = os.getenv("PUBLIC_DASHBOARDS_BUCKET_PROD")
PUBLIC_DASHBOARDS_STAGING_URL = os.getenv(
    "PUBLIC_DASHBOARDS_URL_STAGING", "https://staging.statistiques.inclusion.gouv.fr"
)
PUBLIC_DASHBOARDS_PROD_URL = os.getenv("PUBLIC_DASHBOARDS_URL_PROD", "https://statistiques.inclusion.gouv.fr")


# Deployment environment — capabilities (is_server, owns_shared_db) live in web/environment.py.
# "prod" (matometa), "staging" (autometa-staging), "review" (PR apps); unset ⇒ "dev" (local).
try:
    ENV = Environment.current(os.getenv("AUTOMETA_ENV"))
except ValueError as exc:
    # Why: le crash survient à l'import, avant init_sentry() — sans capture explicite,
    # une valeur AUTOMETA_ENV invalide tuerait le boot sans rien remonter à Sentry.
    sentry_sdk.init(dsn=os.getenv("SENTRY_DSN", ""))
    sentry_sdk.capture_exception(exc)
    sentry_sdk.flush()
    raise

if ENV.seeds_fixtures:
    # Why: la conversation d'administrateur du jeu de démonstration (lib/review_fixtures.py) appartient
    # à une adresse fictive, pour n'entrer dans l'historique d'aucun administrateur réel.
    ADMIN_USERS.append("admin.demo@example.org")

# CORS allowed origins for /api/query (comma-separated URLs)
# Why: une origine de cette liste lit et écrit sur /api/query avec la session du visiteur ; sur un serveur,
# une page servie sur le port 5000 du poste du visiteur n'en fait partie que si la variable la nomme.
CORS_ALLOWED_ORIGINS = {
    origin.strip()
    for origin in os.getenv(
        "CORS_ALLOWED_ORIGINS",
        "https://matometa.osc-fr1.scalingo.io,https://autometa.inclusion.gouv.fr"
        + ("" if ENV.is_server else ",http://localhost:5000,http://127.0.0.1:5000"),
    ).split(",")
    if origin.strip()
}

if not ENV.is_server and "ADMIN_USERS" not in os.environ:
    # Why: l'identité par défaut d'un poste local y est admin ; sur un serveur elle ne l'est jamais.
    ADMIN_USERS.append("admin@localhost")

# Claude Code OAuth token (injected by oauth-proxy or set manually)
CLAUDE_CODE_OAUTH_TOKEN = os.getenv("CLAUDE_CODE_OAUTH_TOKEN")
# Audit des conversations : le modèle qui lit chaque lot, et celui, différent, qui contre-vérifie les incidents graves.
AUDIT_AUDITOR_MODEL = os.getenv("AUDIT_AUDITOR_MODEL", "opus")
AUDIT_VERIFIER_MODEL = os.getenv("AUDIT_VERIFIER_MODEL", "fable")
AUDIT_GROUPER_MODEL = os.getenv("AUDIT_GROUPER_MODEL", "opus")
# Why: the audit shares the chat's subscription; a night that reads too much leaves nothing for the morning.
AUDIT_BATCHES_PER_NIGHT = int(os.getenv("AUDIT_BATCHES_PER_NIGHT") or 4)
# Où l'auteur d'une conversation peut discuter d'une erreur que l'audit lui a signalée.
AUDIT_DISCUSSION_CHANNEL = os.getenv("AUDIT_DISCUSSION_CHANNEL", "#équipe-autometa")
# Le ticket qu'un problème accepté devient dans le Backlog unifié : son équipe et son statut de départ.
AUDIT_TICKET_TEAM = os.getenv("AUDIT_TICKET_TEAM", "Autometa")
AUDIT_TICKET_STATUS = os.getenv("AUDIT_TICKET_STATUS", "Bac à sable 🏝️")

# Skip CLI auth check (local dev convenience)
SKIP_CLI_AUTH_CHECK = os.getenv("SKIP_CLI_AUTH_CHECK", "false").lower() == "true"

# Ceiling of agent turns per web process. Below it, the container's memory decides how many play
# (TaskRunner.has_room); without a readable memory limit, the ceiling alone applies.
MAX_CONCURRENT_AGENTS = int(os.getenv("MAX_CONCURRENT_AGENTS", "12"))

# Tool call budget per agent turn (0 = unlimited)
MAX_TOOL_CALLS = int(os.getenv("MAX_TOOL_CALLS", "200"))
TOOL_CALL_WARNING = int(os.getenv("TOOL_CALL_WARNING", "50"))

# Notion integration
NOTION_TOKEN = os.getenv("NOTION_TOKEN")
NOTION_REPORTS_DB = os.getenv("NOTION_REPORTS_DB")
NOTION_TAGS_DB = os.getenv("NOTION_TAGS_DB")
NOTION_BACKLOG_DB = os.getenv("NOTION_BACKLOG_DB")
NOTION_ANNUAIRE_DB = os.getenv("NOTION_ANNUAIRE_DB")
NOTION_CAMPAIGNS_DB = os.getenv("NOTION_CAMPAIGNS_DB")
FIGMA_ACCESS_TOKEN = os.getenv("FIGMA_ACCESS_TOKEN")


# Application Slack « Autometa » : son bot écrit les alertes, les envois des agents, les cartes et les réponses.
SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "")
SLACK_ALERT_CHANNEL = os.getenv("SLACK_ALERT_CHANNEL", "")

# Écoute de Slack en Socket Mode : liens collés, mentions, raccourci.
SLACK_CHAT_APP_TOKEN = os.getenv("SLACK_CHAT_APP_TOKEN", "")
# Why: Slack remet chaque événement à une seule connexion, au hasard : une seule instance écoute, celle qui le demande.
SLACK_CHAT_LISTEN = os.getenv("SLACK_CHAT_LISTEN", "false").lower() == "true"
# Why: l'image d'un graphique demande merman-cli (bin/install_merman.sh) : quelques dizaines de Mo et de
# millisecondes par rendu, dans un processus à part.
SLACK_CHART_IMAGES = os.getenv("SLACK_CHART_IMAGES", "false").lower() == "true"
# Un lien de conversation ou de tableau de bord devient un Work Object de Slack ; un permalien garde sa carte.
SLACK_WORK_OBJECTS = os.getenv("SLACK_WORK_OBJECTS", "false").lower() == "true"


# Scalingo — lancement d'un conteneur one-off pour les runs manuels de cron.
SCALINGO_API_TOKEN = os.getenv("SCALINGO_API_TOKEN", "")
# Why: Scalingo injecte `APP` dans chaque conteneur — la lire évite de recopier un nom d'app par
# environnement, donc de lancer un conteneur de staging dans la production.
SCALINGO_APP_NAME = os.getenv("SCALINGO_APP_NAME") or os.getenv("APP", "")
SCALINGO_API_URL = os.getenv("SCALINGO_API_URL", "https://api.osc-fr1.scalingo.com")

# autometa-jobs — autonomous agent job runner (orchestrator)
AUTOMETA_JOBS_URL = os.getenv("AUTOMETA_JOBS_URL", "").rstrip("/")
AUTOMETA_JOBS_API_KEY = os.getenv("AUTOMETA_JOBS_API_KEY", "")
# All pipelines share one Scaleway worker container, so the job-definition id is global rather than per-pipeline.
AUTOMETA_JOBS_DEFINITION_ID = os.getenv("AUTOMETA_JOBS_DEFINITION_ID", "")

# Grist (webinaire data)
GRIST_API_KEY = os.getenv("GRIST_API_KEY")
GRIST_WEBINAIRES_DOC_ID = os.getenv("GRIST_WEBINAIRES_DOC_ID")

# Livestorm API
LIVESTORM_API_KEY = os.getenv("LIVESTORM_API_KEY")

# Tally API (form submissions as a data source)
TALLY_API_KEY = os.getenv("TALLY_API_KEY")

# Airtable API — lecture seule (suivi des commandes et devis Mon Récap)
AIRTABLE_TOKEN = os.getenv("AIRTABLE_TOKEN")

# Datadog Logs API — lecture des logs applicatifs (site EU). Rétention 30 jours.
DATADOG_API_KEY = os.getenv("DATADOG_API_KEY")
DATADOG_APP_KEY = os.getenv("DATADOG_APP_KEY")
DATADOG_SITE = os.getenv("DATADOG_SITE", "datadoghq.eu")

# GitHub API — cron scripts read public repos; an unscoped token lifts the rate limit (60 → 5000 req/h)
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")

# Redis (Scalingo provides SCALINGO_REDIS_URL)
REDIS_URL = os.getenv("REDIS_URL") or os.getenv("SCALINGO_REDIS_URL") or "redis://localhost:6379/0"

# Web server
WEB_WORKERS = int(os.getenv("WEB_WORKERS", os.cpu_count() or 1))

# Memory profiling (diagnostic): log RSS/heap stats every N seconds; 0 disables.
# DEEP adds a heap-type histogram + tracemalloc — heavier, so off by default.
MEMORY_PROFILE_INTERVAL = int(os.getenv("MEMORY_PROFILE_INTERVAL", "300"))
MEMORY_PROFILE_DEEP = os.getenv("MEMORY_PROFILE_DEEP", "false").lower() == "true"

# Garde-fou mémoire : au-delà de cette part de la limite du conteneur (swap compris), l'agent le plus gourmand est tué.
MEMORY_GUARD_THRESHOLD = float(os.getenv("MEMORY_GUARD_THRESHOLD", "0.85"))
MEMORY_GUARD_INTERVAL = float(os.getenv("MEMORY_GUARD_INTERVAL", "5"))

# Additional directories the agent can access (beyond working directory)
KNOWLEDGE_DIR = BASE_DIR / "knowledge"
ADDITIONAL_DIRS = ["/tmp", str(DATA_DIR / "cache"), str(INTERACTIVE_DIR), str(KNOWLEDGE_DIR)]

# Scalingo injecte APP (nom de l'app : matometa, autometa-staging, autometa-staging-prNNN).
APP_NAME = os.getenv("APP", ENV.value)

# Sentry
SENTRY_DSN = os.getenv("SENTRY_DSN", "")
SENTRY_ENVIRONMENT = ENV.value
SENTRY_TRACES_SAMPLE_RATE = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.2"))
SENTRY_PROFILES_SAMPLE_RATE = float(os.getenv("SENTRY_PROFILES_SAMPLE_RATE", "0"))

# Data Inclusion datawarehouse (PostgreSQL via SSH tunnel)
DATA_INCLUSION_DATABASE_URL = os.getenv("DATA_INCLUSION_DATABASE_URL", "")
DATA_INCLUSION_SSH_HOST = os.getenv("DATA_INCLUSION_SSH_HOST", "")
DATA_INCLUSION_SSH_USER = os.getenv("DATA_INCLUSION_SSH_USER", "")
DATA_INCLUSION_SSH_KEY = os.getenv("DATA_INCLUSION_SSH_KEY", "")
DATA_INCLUSION_SSH_KEY_PASSPHRASE = os.getenv("DATA_INCLUSION_SSH_KEY_PASSPHRASE", "")

# autometa_tables_db — tables Metabase centralisées (connexion directe Scalingo)
AUTOMETA_TABLES_DATABASE_URL = os.getenv("AUTOMETA_TABLES_DATABASE_URL", "")

# Base Dora staging — lecture seule stricte (test des migrations de données Dora).
# Jamais d'écriture, et ses données ne sont jamais mélangées aux autres sources.
DORA_STAGING_DB_URL = (os.getenv("DORA_STAGING_DB_URL") or "").replace("postgres://", "postgresql://")

# DSN du rôle restreint au schéma dashboard_storage de la DB applicative (persistance des TDB)
DASHBOARD_STORAGE_DB_URL = (os.getenv("DASHBOARD_STORAGE_DB_URL") or "").replace("postgres://", "postgresql://")

# Base applicative de Mon Récap — accès explicite uniquement (lecture/écriture), jamais pour l'analyse.
MONRECAP_APPLI_DB_URL = (os.getenv("MONRECAP_APPLI_DB_URL") or "").replace("postgres://", "postgresql://")

# Matomo Tag Manager (frontend instrumentation). Both must be set; otherwise no snippet is injected.
MATOMO_TRACKING_URL = os.getenv("MATOMO_TRACKING_URL", "")
MATOMO_TAG_MANAGER_CONTAINER_ID = os.getenv("MATOMO_TAG_MANAGER_CONTAINER_ID", "")


EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "minishlab/potion-multilingual-128M")
# Why: pinned so the web process and the nightly job read the same files, and a new upload on the Hub changes nothing
# until a pull request moves this revision.
EMBEDDING_MODEL_REVISION = os.environ.get("EMBEDDING_MODEL_REVISION", "73908c3438cf03b6a01bcb9611d62b23d0726f08")
EMBEDDING_BATCH_SIZE = int(os.environ.get("EMBEDDING_BATCH_SIZE", "32"))
EMBEDDING_CRON_LIMIT = int(os.environ.get("EMBEDDING_CRON_LIMIT", "1000"))
SIMILAR_CONVERSATIONS_MAX_DISTANCE = float(os.environ.get("SIMILAR_CONVERSATIONS_MAX_DISTANCE", "0.75"))


# Why: /tmp est partagé par toutes les conversations du conteneur : chacune y a son dossier de travail, créé par
# web/agents/cli.py. Fixe, et non tempfile.gettempdir() : dans l'agent, TMPDIR pointe déjà sur ce dossier.
WORKDIR_ROOT = Path("/tmp")


def agent_conversation_id() -> str | None:
    """Conversation id injected by web/agents/cli.py:_build_env() into the agent subprocess."""
    return os.getenv("AUTOMETA_CONVERSATION_ID")


def agent_user_email() -> str | None:
    """User email injected by web/agents/cli.py:_build_env() into the agent subprocess."""
    return os.getenv("AUTOMETA_USER_EMAIL")


def query_failures_path() -> str | None:
    """Fichier où un cron de TDB note ses requêtes en échec, injecté par web/cron.py:execute_task()."""
    return os.getenv("AUTOMETA_QUERY_FAILURES_FILE")


def dashboard_slug() -> str | None:
    """Slug du tableau de bord dont le cron tourne, injecté par web/cron.py:execute_task()."""
    return os.getenv("AUTOMETA_DASHBOARD_SLUG")
