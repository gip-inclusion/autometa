"""Masquage des secrets dans un texte destiné à être affiché, journalisé ou stocké."""

import base64
import re

from lib.sources import load_config

from . import config

# Une valeur de substitution (`PASSWORD`, `${DB_PASSWORD}`, `<mot de passe>`, `***`) n'est pas un secret ; un mot en
# majuscules quelconque peut en être un (`MYSECRETPW`).
NOT_A_PLACEHOLDER = r"(?!(?-i:USER|USERNAME|PASSWORD|PASSWD|PASS|PWD|SECRET|TOKEN)\b|\$\{|<|\*{3})"
# Un nom de paramètre est sensible si l'un de ses segments l'est : `token_auth`, `accessToken`, pas `author`.
SENSITIVE_NAME = (
    r"(?:(?i:(?:[a-z0-9]+[_-])*(?:token|key|apikey|signature|sig|secret|pass|password|passwd|auth)(?:[_-][a-z0-9]+)*)"
    r"|[a-z0-9]+(?:Token|Key|Signature|Secret|Password|Auth))"
)
# Why: formes reconnaissables même quand la valeur n'est pas dans la configuration de cet environnement
# (jeton de prod lu depuis un poste local, clé d'un autre service collée dans une conversation).
PATTERNS = {
    # Why: un mot de passe peut contenir `? # & =` ; un port suivi d'une requête (`https://h:8080?email=a@b.fr`)
    # n'en est pas un, ni une URL suivie d'une adresse dans du JSON compact (`"https://h","contact":"a@b.fr"`).
    "mot de passe de DSN": (
        re.compile(rf"://[^/\s:@\"'\\]*:(?!\d+[/?#]){NOT_A_PLACEHOLDER}[^/\s@\"'\\]+@"),
        "://***@",
    ),
    # Why: un extrait tronqué (« … so_3314:<mot de passe>@hôte ») perd le schéma. Une adresse e-mail précédée d'un
    # libellé (`requester:prenom.nom@…`) n'en est pas un : le mot de passe mêle lettres et chiffres, sans point.
    "identifiants user:mot de passe": (
        re.compile(
            r"(?<![\w.-])(?i:(?!mailto:))([\w.-]+):(?=[^\s@]*\d)(?=[^\s@]*[A-Za-z])[\w\-+/=!%]{16,}@(?=[\w-]+\.[\w.-]+)"
        ),
        r"\1:***@",
    ),
    "paramètre d'URL sensible": (re.compile(rf"([?&]{SENSITIVE_NAME}=)[^&\s'\"\\]+"), r"\1***"),
    "variable secrète": (
        re.compile(
            rf"\b([A-Z][A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|_KEY|APIKEY)\s*[=:]\s*\\?[\"']?){NOT_A_PLACEHOLDER}"
            r"(?=[^\s\"',;]*\d)[\w\-+/=.:]{8,}"
        ),
        r"\1***",
    ),
    # Why: une valeur entre guillemets peut se trouver dans du JSON échappé (`\"password\": \"…\"`) : la barre
    # oblique inverse reste en place, sinon le guillemet qu'elle protège ferait éclater le JSON. Le nom peut porter un
    # préfixe (`db_password`).
    "champ secret": (
        re.compile(
            r"(?i)([\"']?(?<![a-z0-9])(?:password|passwd|pwd|secret|client_secret|x-api-key|api[_-]?key|access[_-]?token"
            r"|auth[_-]?token|private[_-]?key)\\?[\"']?\s*[:=]\s*)"
            rf"(?:(\\?[\"']){NOT_A_PLACEHOLDER}[^\"'\\\n]{{6,}}(?=\\?[\"'])|{NOT_A_PLACEHOLDER}(?=[^\s\"',;]*\d)[^\s\"',;\\]{{8,}})"
        ),
        r"\1\2***",
    ),
    "jeton JWT": (re.compile(r"eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}"), "***"),
    "jeton Matomo": (re.compile(r"(token_auth\W{1,4})[0-9a-f]{32}"), r"\1***"),
    "clé autometa-jobs": (re.compile(r"pmk_[A-Za-z0-9]{16,}"), "pmk_***"),
    # Why: « Basic authentification » n'est pas un en-tête ; un base64 d'identifiants mêle majuscules et chiffres.
    "en-tête d'autorisation": (
        re.compile(r"(Bearer |Basic (?=[A-Za-z0-9+/=]*\d)(?=[A-Za-z0-9+/=]*[A-Z]))[A-Za-z0-9._\-+/=]{16,}"),
        r"\1***",
    ),
    "jeton de service": (
        re.compile(
            r"\b(?:xox[abposr]-[A-Za-z0-9-]{10,}|gh[pousr]_[A-Za-z0-9]{20,}|mb_[A-Za-z0-9+/=]{20,}|AKIA[0-9A-Z]{16})"
        ),
        "***",
    ),
    "jeton Notion": (re.compile(r"\b(?:ntn_[A-Za-z0-9]{20,}|secret_[A-Za-z0-9]{30,})"), "***"),
    "clé Anthropic": (re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"), "sk-ant-***"),
}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Why: un lien présigné est fait pour être remis à l'utilisateur (diff Zendesk, export) ; sa signature n'ouvre que ce
# fichier, et pour peu de temps. Seuls ses paramètres X-Amz-* sont épargnés, les masquer rend le lien mort : le reste du
# lien, et ce qui le suit sans espace (sortie CSV), est masqué comme ailleurs.
PRESIGNED_PARAM = re.compile(r"([?&]X-Amz-[A-Za-z-]+=[\w%./~-]+)")


# Why: la liste se lit dans les noms des réglages, pas dans une liste tenue à la main : une clé ajoutée plus tard à
# web/config.py ou à sources.yaml est masquée sans qu'on y pense.
SECRET_SETTING = re.compile(r"(?:TOKEN|SECRET|PASSWORD|PASSPHRASE|_KEY|DATABASE_URL|_DB_URL|_DSN)$")
SECRET_FIELDS = {"token", "api_key", "password", "basic_auth", "client_secret", "database_url", "ssh_key"}


def fields(node: object, names: set[str]) -> list[str]:
    """Les valeurs des champs nommés `names` dans la configuration des sources, à toute profondeur."""
    if not isinstance(node, dict):
        return []
    found = [value for key, value in node.items() if key in names and isinstance(value, str)]
    return found + [value for child in node.values() for value in fields(child, names)]


def known_secrets() -> list[str]:
    """Valeurs secrètes résolues, dont celles de config/sources.yaml, et les identifiants Basic tels qu'encodés."""
    values = [
        value
        for name, value in vars(config).items()
        if isinstance(value, str) and (SECRET_SETTING.search(name) or (name.endswith("URL") and "@" in value))
    ]
    sources = load_config()
    values += fields(sources, SECRET_FIELDS)
    pairs = [f":{config.SCALINGO_API_TOKEN}", *fields(sources, {"basic_auth"})]
    # Why: un en-tête `Authorization: Basic` porte ces identifiants encodés en base64, jamais en clair : seule leur forme
    # encodée permet de reconnaître à coup sûr nos propres identifiants (Metabase RDVI, Scalingo).
    values += [base64.b64encode(p.encode()).decode() for p in pairs if p and not p.endswith(":") and "${env." not in p]
    # Why: un mot seul (`autometa`, valeur de développement de S3) n'est jamais un secret généré, et le masquer
    # partout casserait le texte ordinaire (`autometa_tables_db`, les adresses du site).
    return [v for v in values if len(v) > 6 and not v.isalpha() and not v.startswith("${env.")]


def secret_kinds(text: str) -> list[str]:
    """Les sortes de secrets présents en clair dans le texte, paramètres de liens présignés exceptés."""
    text = PRESIGNED_PARAM.sub("", text)
    kinds = [kind for kind, (rx, _) in PATTERNS.items() if any("***" not in m.group(0) for m in rx.finditer(text))]
    if any(secret in text for secret in known_secrets()):
        kinds.append("secret de configuration")
    return kinds


def redact(text: str) -> str:
    """Retire d'un texte tout ce qui pourrait être un secret, paramètres de liens présignés exceptés."""
    secrets = known_secrets()
    parts = PRESIGNED_PARAM.split(text)
    return "".join(part if index % 2 else mask(part, secrets) for index, part in enumerate(parts))


def mask(text: str, secrets: list[str]) -> str:
    """Le texte, formes de secrets et valeurs connues remplacées."""
    for rx, replacement in PATTERNS.values():
        text = rx.sub(replacement, text)
    for secret in secrets:
        text = text.replace(secret, "***")
    return text
